"""Every --json output keeps its keys and types: the shape of each command's real output against the one kept in
tests/json_snapshots/.

The schema files (test_schemas.py) refuse a key they do not name. They cannot see an optional key that is no longer
sent, a null that became always text, or a change inside the parts they leave open (a plan's request, expected and
before); a snapshot can, and it also shows an edit made to the code and its schema together. Besides: one key name
means one kind of value in every command, but for the exceptions docs/json-output.md lists, and that page names every
key. Offline, on the made-up sample.

After a change made on purpose: TW_S3_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_json_snapshots.py, then read the
diff. A key gone or of another kind breaks scripts and goes under Breaking in the changelog."""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path

import json_shapes as JS
import pytest
import schema_check as SC
import tidewater_s3.cli as cli
from test_cli_output_coverage import no_aws, sample, sample_buckets  # noqa: F401
from test_exit_codes import B, argv_for, places, run, strict_json, subcommands  # noqa: F401
from tidewater_toolkit import console as kit_console

ROOT = Path(__file__).resolve().parents[1]
KEPT = Path(__file__).parent / "json_snapshots"
DOC = ROOT / "docs" / "json-output.md"
UPDATE = "TW_S3_UPDATE_SNAPSHOTS"

EU = "ledger-prod-euw1-r6d3"
LOOSE = "old-website-backup-2019"
EMPTIED = "campaigns-qa-use1-m4q1"
ROLE = "arn:aws:iam::111122223333:role/reports"
QUEUE = "arn:aws:sqs:us-east-1:111122223333:incoming"
NEW = "new --owner sales --project crm --environment dev --sensitivity internal --retention 365"
EVERYDAY = "(everyday)"       # the command line test_exit_codes.py has for it

# The command lines each snapshot is made from, run in this order on one sample account of the command's own.
# @EACH: every sample bucket in turn, where a refusal is allowed. @T: a temporary folder. @VERSION: an old version's ID.
LINES: dict[str, list[str]] = {
    "access": ["access @EACH"],
    "access-point": [f"access-point {B} list", f"access-point {B} add analysts --folder reports/",
                     f"access-point {B} add analysts --folder reports/ --apply", f"access-point {B} list",
                     f"access-point {B} remove sales-finance"],
    "accounts": ["accounts"],
    "adopt": [f"adopt {LOOSE} --owner sales --project web --environment prod --sensitivity internal --retention 365"],
    "apply": [EVERYDAY],
    "backup": [f"backup {B} weekly", f"backup {B} off"],
    "change": [f"change {B} --retention 30 --add-folder exports=7 --tag team=blue", f"change {B} --retention 30 --apply --confirm {B}"],
    "check": [f"limit {B} 5 --apply", f"storage {B} --old-version-days 30 --apply", "check", "check --fix-plan", "check --region us-east-1"],
    "copy-jobs": [f"copy-jobs {B}", f"replicate {B} {EU} --existing --apply", f"copy-jobs {B}"],
    "cors": [f"cors {B}", f"cors {B} upload https://a.example", f"cors {B} upload https://a.example --apply", f"cors {B}", f"cors {B} off"],
    "delete": [f"{NEW} --name my-own-bucket --apply", "delete my-own-bucket --confirm my-own-bucket"],
    "doctor": ["doctor", "doctor --offline"],
    "empty": [f"empty {B}", f"empty {EMPTIED} --apply --confirm {EMPTIED}", f"empty {EMPTIED} --stop"],
    "export": [f"export {B}", f"export {B} --out @T/main.tf.json"],
    "exposure": ["exposure"],
    "files": [f"files {B} --sample", f"files {B} notes/ --versions --sample", f"files {EU} --encryption --object-lock --sample",
              f"files {EU} notes/ --versions --encryption --object-lock --sample",
              f"files {EU} --replication --sample", f"files {EU} notes/ --versions --replication --sample",
              f"files {EU} --metadata --sample", f"files {EU} notes/ --versions --metadata --sample",
              f"files {EU} --checksums --sample", f"files {EU} notes/ --versions --checksums --sample",
              f"files {EU} reports/ --tag project=crm --sample", f"files {EU} notes/ --versions --tag project --sample"],
    "get": [f"get {B} README.txt @T/dl --sample"],
    "grant": [f"grant {B} {ROLE} read", f"grant {B} {ROLE} read-write --folder landing --apply"],
    "history": ["history", "history --metric cost --range 90d", "history --metric objects --range all"],
    "install": ["install", "install --apply --dir @T/units"],
    "inventory": [f"inventory {B} daily", f"inventory {B} off"],
    "limit": [f"limit {B} 5", f"limit {B} 5 --plan-file @T/limit.json", f"limit {B} 5 --apply", f"limit {B} off"],
    "link": [f"link {B} README.txt --sample"],
    "lock": [f"lock {B} --lock-days 30"],
    "network": [f"network {B}", "network @EACH", f"network {B} only --vpce vpce-0a1b2c3d4e5f60718"],
    "new": [f"{NEW} --offline", f"{NEW} --folder landing=30 --apply",
            "new --offline --kind express --zone use1-az4 --name example-cache --owner example --environment dev "
            "--sensitivity internal --retention 30"],
    "notify": [f"notify {B} created {QUEUE} --folder landing"],
    "owners": ["owners"],
    "put": [f"put {B} @T/up.txt --sample"],
    "reads": ["reads"],
    "regions": ["regions"],
    "replicate": [f"replicate {B} {EU} --folder raw", f"replicate {B} off"],
    "class": [f"class {B} README.txt GLACIER --sample", f"class {B} README.txt GLACIER --apply --sample"],
    "restore": [f"restore {B} notes/plan.md v5a --sample"],
    "revoke": [f"grant {B} {ROLE} read --apply", f"revoke {B} {ROLE} read"],
    "rm": [f"rm {B} README.txt --confirm README.txt --sample", f"rm {B} reports/ --folder --confirm reports/ --sample"],
    "scan": [f"scan {B} on --folder incoming", f"scan {B} off"],
    "schedule": ["schedule", "schedule --kind cron --dir @T/units"],
    "serve": [EVERYDAY],
    "settings": ["settings", "settings --upgrade --settings @T/old.toml", "settings --upgrade --apply --settings @T/old.toml"],
    "setup": ["setup --offline", "setup --kms --log-buckets --offline"],
    "sizes": ["sizes"],
    "stop-managing": ["stop-managing campaigns-qa-use1-m4q1", "stop-managing campaigns-qa-use1-m4q1 --apply"],
    "storage": [f"storage {B}", f"storage {B} smart"],
    "tables": ["tables list", "tables show @TABLES",
               "tables new sales-lake --owner sales --environment prod --sensitivity internal",
               "tables new sales-lake --owner sales --environment prod --sensitivity internal --apply",
               "tables namespace sales-lake add orders", "tables maintenance sales-lake off",
               "tables analytics on", "tables delete sales-lake --confirm sales-lake"],
    "tiering": [f"tiering {B} on --archive 90 --deep 180", f"tiering {B} off"],
    "tips": ["tips"],
    "uploads": [f"uploads {B} --sample"],
    "old-versions": [f"old-versions {B} --sample", f"old-versions {B} --days 1 --limit 1 --sample",
                     f"old-versions {B} --file notes/plan.md --sample"],
    "versions": [f"versions {B} notes/plan.md --sample", f"versions {B} notes/plan.md --limit 1 --sample",
                 f"versions {B} notes/plan.md --at 2020-01-01 --sample", f"versions {B} README.txt --at 2099-01-01 --sample"],
    "undo": [EVERYDAY],
    "uninstall": ["uninstall"],
    "who": ["who @EACH"],
    # Any command, refused, failed or written wrong.
    "error": ["who no-such-bucket-here", "apply /no/such/plan.json", "check --colour blue"],
}
# openapi answers OpenAPI's own document, held word for word by test_openapi_drift.py.
ELSEWHERE = {"openapi"}


def outputs(name, places, monkeypatch):
    """(command line, document) for each of the command's lines; a refusal nobody expected fails."""
    aws = places.sample.aws
    done = kit_console.EnsureResult("planned", "http://127.0.0.1:1", [kit_console.Step("plug-in file", "would")])
    monkeypatch.setattr(kit_console, "ensure", lambda *a, **k: done)
    if name == "doctor":      # the same on every machine: one with no AWS CLI
        (places.tmp / "bin").mkdir(exist_ok=True)
        monkeypatch.setenv("PATH", str(places.tmp / "bin"))
    if name == "settings":    # a file from an earlier version, for --upgrade
        (places.tmp / "old.toml").write_text('console_section = "data"\n')
    for line in LINES[name]:
        if line == EVERYDAY:
            tries = [argv_for(name, places)]
        else:
            words = [w.replace("@T/", f"{places.tmp}/") for w in line.split()]
            if "@TABLES" in words:
                listed = strict_json(run(["tables", "list", "--json"], aws)[1])["buckets"]
                tries = [[b["name"] if w == "@TABLES" else w for w in words] for b in listed]
            else:
                tries = [[b if w == "@EACH" else w for w in words]
                         for b in (sample_buckets(places.sample) if "@EACH" in words else [B])]
        answered = 0
        for argv in tries:
            doc = strict_json(run([*argv, "--json"], aws)[1])
            refused = isinstance(doc, dict) and doc.get("status") == "error"
            if refused != (name == "error"):
                assert "@EACH" in line, (line, doc)
                continue
            answered += 1
            if name in ("error", argv[0]):       # not the lines that only set the scene
                yield line, doc
        assert answered, f"{line}: refused for every bucket"


def snapshot(name, docs) -> str:
    """What the outputs held, then the keys the schema file allows that none of them had."""
    shape = JS.Shape()
    for doc in docs:
        shape.add(doc, f"cli/{name}.json")
    seen = shape.kinds
    declared = JS.declared(f"cli/{name}.json")
    unseen = sorted(at for at in declared if at not in seen and not any(at.startswith(a) for a in
                    (f"{u}{s}" for u in declared if u not in seen for s in (".", "[]"))))
    head = [f"# tw-s3 {name} --json" if name != "error" else "# any command that is refused or fails, with --json"]
    tail = ["", "# allowed by the schema file, not in these outputs", *unseen] if unseen else []
    return "\n".join([*head, *shape.lines(), *tail]) + "\n"


def compare(name: str, now: str) -> None:
    path = KEPT / f"{name}.txt"
    if os.environ.get(UPDATE) == "1":
        KEPT.mkdir(exist_ok=True)
        path.write_text(now, encoding="utf-8")
        return
    assert path.is_file(), f"no snapshot for {name}: run with {UPDATE}=1 to make it"
    diff = list(difflib.unified_diff(path.read_text(encoding="utf-8").splitlines(), now.splitlines(), "kept", "now", lineterm="", n=0))
    assert not diff, (f"tw-s3 {name} --json changed shape. If that was meant, run this test with {UPDATE}=1, update "
                      "schemas/ and docs/json-output.md, and the changelog if a key went or changed kind:\n" + "\n".join(diff))


# ------------------------------------------------------------ the snapshots

def test_every_command_has_a_snapshot_and_every_snapshot_a_command():
    assert set(LINES) | ELSEWHERE == set(subcommands()) | {"error"}
    assert {p.stem for p in KEPT.iterdir()} == set(LINES)


@pytest.mark.parametrize("name", sorted(LINES))
def test_the_output_keeps_its_shape(name, places, monkeypatch):
    compare(name, snapshot(name, [doc for _, doc in outputs(name, places, monkeypatch)]))


def test_a_changed_output_is_named(places, monkeypatch):
    """Each change the schema files let through fails here, with the key in the message."""
    monkeypatch.delenv(UPDATE, raising=False)
    docs = [doc for _, doc in outputs("check", places, monkeypatch)]
    compare("check", snapshot("check", docs))

    def says(change, expected):
        for doc in docs:
            for entry in doc["buckets"]:
                change(entry)
            assert SC.against(doc, "cli/check.json") == []       # the schema file sees nothing wrong
        with pytest.raises(AssertionError, match=re.escape(expected)):
            compare("check", snapshot("check", docs))
    says(lambda e: "fix_plan" in e and e["fix_plan"]["request"].update(brand_new="x"), "+.buckets[].fix_plan.request.brand_new")
    says(lambda e: e.pop("grants", None), "-.buckets[].grants?: list")


def test_a_snapshot_holds_no_name_or_value():
    text = "".join(p.read_text(encoding="utf-8") for p in KEPT.iterdir())
    assert B not in text and "111122223333" not in text and "arn:aws" not in text


def test_the_shape_reader(tmp_path, monkeypatch):
    monkeypatch.setattr(SC, "SCHEMAS", tmp_path)
    (tmp_path / "x.json").write_text("""{"type": "object", "properties": {
        "n": {"type": "number"}, "by": {"type": "object", "additionalProperties": {"type": "integer"}},
        "open": {"type": "object", "additionalProperties": {}},
        "rows": {"type": "array", "items": {"type": "object", "properties": {"a": {"type": ["string", "null"]},
                                                                             "b": {"type": "boolean"}}}}}}""")
    shape = JS.Shape()
    shape.add({"n": 5, "by": {"crm": 1}, "open": {"k": {"deep": {"deeper": 1}}}, "rows": [{"a": "x", "b": True}, {"a": None}]}, "x.json")
    assert shape.lines() == ["(document): object", ".by: object", ".by.*: whole number", ".n: number", ".open: object",
                             ".open.k: object", ".open.k.deep: object", ".rows: list", ".rows[]: object",
                             ".rows[].a: null or text", ".rows[].b?: true/false"]


# ------------------------------------------------------------ the same name, the same kind, in every command

# Key names that hold different kinds of value in different places, as first sent. Scripts rely on them, so they stay;
# docs/json-output.md lists them. A new key takes a name of its own or the kind the name already has.
MIXED = {
    "access_points": {"list of object", "text"},
    "buckets": {"list of object", "list of text", "number"},
    "encryption": {"table", "text"},
    "errors": {"list of object", "table"},
    "files": {"list of object", "table"},
    "grants": {"list of object", "list of text"},
    "managed": {"number", "true/false"},
    "notes": {"list of object", "list of text"},
    "parts": {"list of object", "number"},
    "problems": {"list of text", "table"},
    "public": {"text", "true/false"},
    "refused": {"list of object", "list of text"},
    "regions": {"list of object", "list of text"},
    "steps": {"list of object", "list of text"},
    "value": {"number", "text"},
    "version": {"number", "text"},
    "versions": {"list of object", "true/false"},
}


def kinds_by_name() -> dict[str, dict[str, list[str]]]:
    """Key name -> the kind of value -> where it has that kind (null aside: whether it may be empty is each place's own)."""
    out: dict[str, dict[str, list[str]]] = {}
    for name in LINES:
        declared = JS.declared(f"cli/{name}.json")
        for at, kinds in declared.items():
            key = at.rsplit(".", 1)[-1]
            kinds = {"number" if k == "whole number" else k for k in kinds - {"null"}}
            if not at or key == "*" or key.endswith("[]") or not kinds or name == "settings":
                continue      # settings: the settings file's own names
            what = " or ".join(sorted(kinds))
            if what == "list":
                what = "list of " + (" or ".join(sorted(declared.get(f"{at}[]", []))) or "any")
            elif what == "object" and f"{at}.*" in declared:
                what = "table"                # keys that are data: names, regions
            out.setdefault(key, {}).setdefault(what, []).append(name + at)
    return out


def test_a_key_name_means_one_kind_of_value_in_every_command():
    mixed = {key: kinds for key, kinds in kinds_by_name().items() if len(kinds) > 1}
    new = {k: v for k, v in mixed.items() if set(v) != MIXED.get(k)}
    assert not new, f"one name, different kinds of value: {new}"
    assert set(MIXED) == set(mixed)


def section(title: str) -> str:
    return DOC.read_text(encoding="utf-8").split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def test_the_page_lists_the_names_with_more_than_one_kind():
    rows = re.findall(r"^\| \x60([a-z_]+)\x60 \|", section("Names with more than one kind of value"), re.M)
    assert rows == sorted(MIXED)


def test_the_page_names_every_key_of_every_command():
    words = set(re.findall(r"[a-z][a-z_0-9]*", DOC.read_text(encoding="utf-8")))
    missing = {f"{name}{at}" for name in LINES if name != "settings" for at in JS.declared(f"cli/{name}.json")
               if (key := at.rsplit(".", 1)[-1].replace("[]", "")) not in ("", "*") and key not in words}
    assert not missing, sorted(missing)
