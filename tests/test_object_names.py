"""Odd object names end to end: spaces, unicode, plus signs, slashes and long paths are listed, uploaded, downloaded,
linked, deleted and restored under exactly the name S3 has.

Runs on the made-up files of sample mode, and on Moto in the extra run (TW_S3_TEST_MOTO=1), where real boto3 requests
are encoded and parsed. Offline either way.
"""

import io
import json
import shlex
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from tidewater_toolkit.serve import Person
from tidewater_toolkit.testing import ACCOUNT

from conftest import typed_in
from tidewater_s3 import files as F
from tidewater_s3.cli import main
from tidewater_s3.sample import Sample
from tidewater_s3.settings import Settings
from tidewater_s3.shown import visible
from tidewater_s3.web import BucketsTool

from test_s3_round_trip import backend  # noqa: F401  (the fixture: Moto, or the sample with no network)

BUCKET = "example-odd-names"
COMPOSED = "caf\N{LATIN SMALL LETTER E WITH ACUTE}"
DECOMPOSED = "cafe\N{COMBINING ACUTE ACCENT}"     # looks the same, another name to S3
LONG = "/".join(["deep-folder-" + "x" * 38] * 19) + "/a.csv"
LONG = "y" * (1024 - len(LONG)) + LONG            # 1,024 bytes, S3's limit
NAMES = [
    "two words.csv", "  leading and trailing  ", "a+b=c&d.csv", "100%.csv", "already%20encoded+name.csv", "what?#1.csv",
    COMPOSED + ".csv", DECOMPOSED + ".csv", "雪/日本語 ファイル.csv", "😀 party.png", "العربية.txt",
    "quote's \"double\" $HOME `x`.csv", "back\\slash.csv", "semi;colon,comma|pipe.csv", "<a>&amp;.xml",
    "line\nbreak.csv", "a//b.csv", "/leading.csv", "/lead/in.csv", "a b/c+d/é f.csv", LONG,
    "雪" * 80 + "/" + "é" * 100 + ".csv",
]


@pytest.fixture
def files(backend):  # noqa: F811
    if backend is not None:
        yield F.SampleFilesAccess(ACCOUNT, [BUCKET], datetime.now(timezone.utc))
        return
    import boto3
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    yield F.FilesAccess(None, Settings())


def tw(files, *argv, typed=None):
    """Run a command: with --json, or as a person at a terminal who types something."""
    out, err = io.StringIO(), io.StringIO()
    if typed is None:
        argv = (argv[0], "--json", *argv[1:])
    code = main(list(argv), out=out, err=err, inp=typed_in(typed or ""), files=files)
    return code, (json.loads(out.getvalue()) if typed is None else out.getvalue()), err.getvalue()


def ok(files, *argv):
    code, doc, err = tw(files, *argv)
    assert code == 0 and not err, (argv, doc, err)
    return doc


def store(files, key, body):
    """Put an object under exactly this key, as another program could (tw-s3 put drops a leading slash)."""
    return files.client("s3", "us-east-1").put_object(Bucket=BUCKET, Key=key, Body=body)["VersionId"]


def walk(files, prefix="", *flags):
    """Every file reached by opening each folder by the key the listing gave, two entries a page."""
    found, after = [], []
    while True:
        page = ok(files, "files", "--limit", "2", *flags, *after, "--", BUCKET, prefix)
        assert page["prefix"] == prefix
        for folder in page["folders"]:
            assert folder["key"] == prefix + folder["name"] and folder["key"] != prefix
            assert ok(files, "files", *flags, "--", BUCKET, folder["key"])["up"] == prefix
            found += walk(files, folder["key"], *flags)
        for f in page["files"]:
            assert f["key"] == prefix + f["name"]
            found.append(f["key"])
        if not page["next"]:
            return found
        after = ["--after=" + page["next"]]


@pytest.mark.parametrize("key", NAMES, ids=range(len(NAMES)))
def test_one_name_through_every_command(files, tmp_path, key):
    old, new, copy = tmp_path / "old", tmp_path / "new", tmp_path / "copy"
    old.write_bytes(b"first")
    new.write_bytes(b"second, longer")
    if key.startswith("/"):
        first = store(files, key, b"first")
        store(files, key, b"second, longer")
    else:
        first = ok(files, "put", BUCKET, str(old), key)["version_id"]
        assert ok(files, "put", BUCKET, str(new), key)["key"] == key
    ok(files, "get", BUCKET, key, str(copy))
    assert copy.read_bytes() == b"second, longer"
    ok(files, "get", BUCKET, key, str(copy), "--version", first, "--overwrite")
    assert copy.read_bytes() == b"first"

    link = urlsplit(ok(files, "link", BUCKET, key)["url"])
    assert unquote(link.path) in ("/" + key, f"/{BUCKET}/{key}") and not link.fragment

    assert ok(files, "rm", BUCKET, key, "--confirm", key)["key"] == key
    code, doc, _ = tw(files, "get", BUCKET, key, str(tmp_path / "gone"))
    assert code == 1 and "There is no file" in json.dumps(doc)
    back = ok(files, "restore", BUCKET, key, first)
    assert (back["key"], back["from_version"]) == (key, first)
    ok(files, "get", BUCKET, key, str(copy), "--overwrite")
    assert copy.read_bytes() == b"first"

    folder = key.rpartition("/")[0] + "/" if "/" in key else ""
    [row] = [f for f in ok(files, "files", BUCKET, folder, "--versions")["files"] if f["key"] == key]
    assert row["version_count"] == 4 and not row["deleted"]


@pytest.mark.parametrize("flags", [(), ("--versions",)])
def test_every_name_is_listed_once_and_every_folder_opens(files, flags):
    before = set(walk(files, "", *flags))   # the sample has files of its own
    for key in NAMES:
        store(files, key, b"x")
    found = walk(files, "", *flags)
    if flags:        # as on S3, a page may end between two versions of a file, which is then on the next page too
        found = [name for n, name in enumerate(found) if found[n - 1:n] != [name]]
    assert len(found) == len(set(found))
    assert set(found) - before == set(NAMES)


def test_a_delete_touches_only_the_name_given(files):
    """Names that would meet if a plus, a percent sign, an accent or a slash were read another way."""
    alike = ["a b", "a+b", "a%20b", "a%2Bb", COMPOSED, DECOMPOSED, "x/y", "/x/y", "x//y", "x%2Fy", "a b "]
    for key in alike:
        store(files, key, key.encode())
    client = files.client("s3", "us-east-1")
    for n, key in enumerate(alike):
        ok(files, "rm", BUCKET, key, "--confirm", key)
        for other in alike[n + 1:]:
            assert client.get_object(Bucket=BUCKET, Key=other)["Body"].read() == other.encode()


def test_a_leading_slash_typed_out_of_habit_still_finds_the_folder(files):
    store(files, "habit/a.csv", b"x")
    for flags in ((), ("--versions",)):
        page = ok(files, "files", BUCKET, "/habit", *flags)
        assert page["prefix"] == "habit/" and [f["name"] for f in page["files"]] == ["a.csv"]
    store(files, "/habit/b.csv", b"x")
    page = ok(files, "files", BUCKET, "/habit")
    assert page["prefix"] == "/habit/" and [f["name"] for f in page["files"]] == ["b.csv"]


def test_a_slash_in_front_is_dropped_when_the_sign_in_may_not_look_there():
    """A person let into one folder only: S3 refuses the look at /habit/, not the folder itself."""
    from botocore.exceptions import ClientError

    class OneFolder:
        def list_objects_v2(self, Prefix, **kw):
            if Prefix != "habit/":
                raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "ListObjectsV2")
            return {"Contents": [{"Key": "habit/a.csv", "Size": 1}]}
    assert F.list_files(OneFolder(), BUCKET, ACCOUNT, "/habit")["files"][0]["key"] == "habit/a.csv"


def test_search_finds_an_accent_written_either_way(files):
    store(files, "menu/" + COMPOSED, b"x")
    store(files, "menu/" + DECOMPOSED, b"x")
    for word in (COMPOSED, DECOMPOSED):
        assert ok(files, "files", BUCKET, "menu", "--search", word)["count"] == 2


@pytest.mark.parametrize("key, typed", [(" spaced out ", " spaced out \n"), ("plain", " plain \r\n"),
                                        ("red\x1b[31m", "red\\x1b[31m\n")])
def test_rm_takes_the_name_as_it_shows_it(files, key, typed):
    store(files, key, b"x")
    code, out, err = tw(files, "rm", BUCKET, key, typed=typed)
    assert code == 0, (out, err)
    assert all(c.isprintable() or c == "\n" for c in out + err)


def test_rm_without_a_terminal_names_the_file_as_it_is(files):
    from types import SimpleNamespace
    out, err = io.StringIO(), io.StringIO()
    nobody = SimpleNamespace(isatty=lambda: False, readline=lambda: "")
    assert main(["rm", BUCKET, "Reports/My File.csv"], out=out, err=err, inp=nobody, files=files) == 1
    assert "--confirm 'Reports/My File.csv' to delete it" in err.getvalue()


def test_rm_still_refuses_another_name(files):
    store(files, " spaced", b"x")
    code, _, err = tw(files, "rm", BUCKET, " spaced", typed="spaced\n")
    assert code == 1 and "nothing was deleted" in err


@pytest.mark.parametrize("key", ["two words/it's $5.csv", COMPOSED + "/a+b.csv", "-dir/a b.csv", "top level.csv", "/lead/a b.csv",
                                 "-dash"])
def test_the_commands_it_suggests_run_as_written(files, key):
    version = store(files, key, b"x")
    words = F.delete_preview(files.client("s3", "us-east-1"), BUCKET, ACCOUNT, key)["words"]
    argv = shlex.split(words.partition("tw-s3 ")[2].removesuffix("."))
    ok(files, "rm", "--confirm=" + key, "--", BUCKET, key)
    ok(files, *[version if a == "VERSION" else a for a in argv])
    look = shlex.split(F.look_command(BUCKET, key).removeprefix("tw-s3 "))
    assert (doc := ok(files, *look))["key"] == key and doc["count"] == 3        # the upload, its delete marker, the copy


@pytest.mark.parametrize("command", ["put", "get", "link", "rm", "restore"])
@pytest.mark.parametrize("key, words", [("é" * 513, "S3 takes at most 1,024"), ("bad" + chr(0xDCFF), "not valid text")],
                         ids=["long", "bytes"])
def test_a_name_s3_cannot_hold_is_refused_plainly(files, tmp_path, command, key, words):
    source = tmp_path / "source"
    source.write_bytes(b"x")
    rest = {"put": [str(source), key], "get": [key, str(tmp_path / "out")], "link": [key],
            "rm": [key, "--confirm", key], "restore": [key, "v1"]}[command]
    code, doc, _ = tw(files, command, BUCKET, *rest)
    assert code == 1 and words in json.dumps(doc)


@pytest.mark.usefixtures("end_user_services")
def test_console_files_card_opens_odd_folders(tmp_path, monkeypatch):
    """Each folder row's address, read back as the service reads it, opens that folder; Up goes back one."""
    sample = Sample(Settings(token_file=str(tmp_path / "t"), tag_rules_file=str(tmp_path / "tags.toml")),
                    folder=tmp_path / "state")
    try:
        tool = BucketsTool(sample.settings, sample.aws, sample.state)
        bucket = sorted(sample.aws.world.buckets)[0]
        original = F.SampleFiles.__init__

        def with_names(self, *args, **kw):
            original(self, *args, **kw)
            for key in NAMES:
                self.put_object(bucket, key, b"x")
        monkeypatch.setattr(F.SampleFiles, "__init__", with_names)

        def visit(prefix):
            page = tool.page(f"buckets/{bucket}/files", {"prefix": prefix}, Person("dana"))
            found = []
            for row in page["rows"]:
                goes = parse_qs(urlsplit(row["open"]).query).get("prefix", [""])[0] if row.get("open") else None
                if row["title"] == "Up one folder":
                    assert prefix.startswith(goes) and prefix[len(goes):].count("/") == 1
                elif goes is not None:
                    assert goes != prefix and goes.startswith(prefix)
                    found += visit(goes)
                else:
                    # The row goes by the exact name; its words show a line break or a control character as its escape.
                    assert row["title"] == visible(row["key"].removeprefix(prefix))
                    found.append(row["key"])
            return found
        assert set(NAMES) <= set(visit(""))
    finally:
        sample.close()


def test_copy_boxes_quote_the_folder():
    for line in F.how_lines(BUCKET, "two words/it's/"):
        argv = shlex.split(line["value"])
        if line["label"] in ("List files", "Every version"):
            assert "two words/it's/" in argv
