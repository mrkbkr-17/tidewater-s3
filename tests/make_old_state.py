"""Writes tests/fixtures/old_state/VERSION.json: plans, undo notes and readings as earlier versions of the tool wrote them.
Not a test; run by hand, only to add a version:

    uv run python tests/make_old_state.py [VERSION ...]

Each version's own source is taken out of Git into a temp folder and its own service plans and applies there, on sample
mode's made-up account. That account is today's (a copy of this source under another name), as the first versions had
none. Nothing is written by hand: a file here is what that version wrote. Offline, no AWS.
"""

from __future__ import annotations

import copy
import dataclasses
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "old_state"
# Version or day: the commit. 0.1.0 to 0.4.0 are from before the rename; the days are of versions between releases:
# 12-15 and 12-17 before undo notes, 12-18 the first undo notes, 12-19 before plans were made once.
VERSIONS = {"0.1.0": "0480685", "0.4.0": "04671da", "0.5.0": "dc62681", "0.6.0": "v0.6.0", "2026-12-15": "9176fde",
            "2026-12-17": "efb5851", "2026-12-18": "25b53d2", "2026-12-19": "04de3a7"}
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)

ROLE = "arn:aws:iam::111122223333:role/made-up-reader"
QUEUE = "arn:aws:sqs:us-east-1:111122223333:incoming"
COPIES = "prod-support-attachments-111122223333-eu-west-1"      # a bucket of the made-up account
OLD = "old-website-backup-2019"                                  # and one made by hand there


def _b(action: str, **fields: Any) -> dict[str, Any]:
    return {"action": action, "bucket": "", "fields": fields}       # "": the bucket the case made first


NEW = {"action": "create", "fields": {"owner": "sales", "purpose": "exports", "environment": "dev", "region": "us-east-1",
                                      "sensitivity": "internal", "retention": "90"}}
GRANT = _b("grant", principal=ROLE, mode="read")
CORS = _b("cors", shape="read", origins=["https://app.example.com"])
TIERS = _b("tiering", choice="on", folder="raw", archive_days="90", deep_days="180")
DAILY = _b("inventory", frequency="daily")
POINT = _b("access-point", do="add", point="team", folder="reports/2026/", mode="read")
ONLY = _b("network", choice="only", kind="vpce", ids="vpce-0a1b2c3d4e5f60718")
COPY = _b("replicate", destination=COPIES)
# id: what is applied in order; the last one is the case, the ones before it make its bucket. A version that cannot do a
# step leaves the case out.
CASES: dict[str, list[dict[str, Any]]] = {
    "create": [NEW],
    "create-directory": [{"action": "create", "fields": {**NEW["fields"], "kind": "express", "zone": "use1-az4"}}],
    "change": [NEW, _b("change", retention="60")],
    "change-folders": [NEW, _b("change", add_folders="raw=7")],
    "change-sensitivity": [NEW, _b("change", sensitivity="confidential")],
    "storage": [NEW, _b("storage", storage="GLACIER:30")],
    "adopt": [{"action": "adopt", "bucket": OLD, "fields": {"owner": "chen-li", "purpose": "archive", "environment": "prod",
                                                            "sensitivity": "internal", "retention": "90"}}],
    "fix": [NEW, {"action": "fix", "bucket": ""}],
    "delete": [NEW, {"action": "delete", "bucket": ""}],
    "grant": [NEW, GRANT],
    "revoke": [NEW, GRANT, {**GRANT, "action": "revoke"}],
    "grant-person": [NEW, _b("grant", principal="person:111122223333:ana-ruiz", mode="read")],
    "notify": [NEW, _b("notify", target=QUEUE, event="created", folder="incoming")],
    "backup-on": [NEW, _b("backup", schedule="weekly")],
    "backup-off": [NEW, _b("backup", schedule="weekly"), _b("backup", schedule="off")],
    "metrics": [NEW, {**_b("metrics"), "on": True}],
    "limit": [NEW, _b("limit", limit_gb="500")],
    "cors-on": [NEW, CORS],
    "cors-off": [NEW, CORS, _b("cors", shape="off")],
    "tiering-on": [NEW, TIERS],
    "tiering-off": [NEW, TIERS, _b("tiering", choice="off", folder="raw")],
    "inventory-on": [NEW, DAILY],
    "inventory-off": [NEW, DAILY, _b("inventory", frequency="off")],
    "replicate-on": [NEW, COPY],
    "replicate-off": [NEW, COPY, _b("replicate", destination="off")],
    "empty": [NEW, _b("empty")],
    "empty-stop": [NEW, _b("empty"), _b("empty", stop=True)],
    "lock": [NEW, _b("lock", object_lock="governance", lock_days="5")],
    "network-only": [NEW, ONLY],
    "network-any": [NEW, ONLY, _b("network", choice="any")],
    "point-add": [NEW, POINT],
    "point-remove": [NEW, POINT, _b("access-point", do="remove", point="sales-team")],
    "scan-on": [NEW, _b("scan", choice="on")],
    "lens": [{"action": "lens", "on": True}],
    "tables-new": [{"action": "tables", "fields": {"do": "new", "name": "web-lake", "region": "us-east-1", "owner": "web",
                                                   "environment": "dev", "sensitivity": "internal", "namespaces": "a",
                                                   "file_removal": "on"}}],
}
WRITES = ("put_", "create_", "delete_")
HISTORY_DAYS = 45      # of the readings' 14 months, kept in the file


def drift(world: Any, bucket: str) -> None:
    """What the repair plan puts back: encryption taken off and versioning paused by hand."""
    config = world.buckets[bucket]["config"]
    config.pop("encryption")
    config["versioning"] = {"Status": "Suspended"}


class Watched:
    """The made-up AWS; look() is called before each write."""

    def __init__(self, inner: Any, look: Any) -> None:
        self.inner, self.look = inner, look

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def client(self, service: str, region: str) -> Any:
        real, look = self.inner.client(service, region), self.look

        class Client:
            def __getattr__(self, name: str) -> Any:
                if name.startswith(WRITES):
                    look()
                return getattr(real, name)
        return Client()

    def s3(self, region: str) -> Any:
        return self.client("s3", region)


# ------------------------------------------------------------ in a process of its own, with the old source first

def old_version(out: Path, version: str) -> None:
    sample = importlib.import_module("tidewater_today.sample")
    today = importlib.import_module("tidewater_today.settings")
    pkg = "tidewater_s3" if importlib.util.find_spec("tidewater_s3") and version not in ("0.1.0", "0.4.0") else "tidewater_buckets"
    old = {m: importlib.import_module(f"{pkg}.{m}") for m in ("settings", "cli", "plan", "recipe")}
    src = Path(old["plan"].__file__)
    assert ROOT not in src.parents, f"this is today's source, not the old one: {src}"
    if hasattr(old["recipe"], "new_code"):
        for m in ("recipe", "cli", "web"):
            importlib.import_module(f"{pkg}.{m}").new_code = lambda: "ab12"
    found: dict[str, Any] = {"version": version, "commit": VERSIONS[version], "plans": {}, "cases": {}, "state": {}}

    def settings(sm: Any, folder: Path) -> Any:
        kind = old["settings"].Settings
        names = {f.name for f in dataclasses.fields(kind)}
        values = {f.name: getattr(sm.settings, f.name) for f in dataclasses.fields(sm.settings) if f.name in names}
        if "state_dir" in names:
            values["state_dir"] = str(folder / "old")
        if "scope" not in kind().name_pattern:
            values["name_pattern"] = kind().name_pattern
        return kind(**values)

    def made_up(folder: Path) -> Any:
        return sample.Sample(today.Settings(token_file=str(folder / "t"), tag_rules_file=str(folder / "tags.toml"),
                                            state_dir=str(folder / "today")), now=lambda: NOW, folder=folder / "today")

    if version == "0.1.0":       # no service yet: the command line, and a plan for a new bucket only
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "plan.json"
            code = old["cli"].main(["new", "--owner", "sales", "--purpose", "exports", "--environment", "dev", "--sensitivity",
                                    "internal", "--retention", "90", "--region", "us-east-1", "--plan-file", str(file), "--account-id",
                                    "111122223333"], out=io.StringIO(), err=sys.stderr)
            assert code == 0
            plan = json.loads(file.read_text())
        found["plans"][plan["checksum"]] = plan
        found["cases"]["create"] = {"steps": [plan["checksum"]]}
        out.write_text(json.dumps(found))
        return

    web, state = (importlib.import_module(f"{pkg}.{m}") for m in ("web", "state"))
    person = importlib.import_module("tidewater_toolkit.serve").Person("someone", "admin")
    for case, bodies in CASES.items():
        folder = Path(tempfile.mkdtemp())
        notes = folder / "old" / "undo"
        seen: list[dict[str, Any]] = []

        def look() -> None:
            seen.extend(json.loads(p.read_text()) for p in notes.glob("*.json"))
        sm = made_up(folder)
        s = settings(sm, folder)
        tool = web.BucketsTool(s, Watched(sm.aws, look), state.State(folder / "old"), clock=lambda: NOW.timestamp())
        steps: list[str] = []
        bucket = ""
        try:
            for body in copy.deepcopy(bodies):
                if body.get("bucket") == "":
                    body["bucket"] = bucket
                if body["action"] == "fix":
                    drift(sm.aws.world, bucket)
                shutil.rmtree(notes, ignore_errors=True)
                seen.clear()
                doc = tool.plan({"type": "s3_bucket", **body}, person)
                plan = doc["plan"]
                if not plan["calls"]:
                    raise LookupError("nothing to do")
                bucket = plan["bucket"]
                answer = tool.apply({"plan": plan, "confirm": doc.get("confirm_name")}, person)
                if answer["status"] != "done":
                    raise LookupError(answer["result"]["message"])
                found["plans"][plan["checksum"]] = plan
                steps.append(plan["checksum"])
        except Exception as e:
            print(f"  {version} {case}: left out ({type(e).__name__}: {str(e)[:110]})")
            continue
        finally:
            kept = [(p.name, json.loads(p.read_text())) for p in notes.glob("*.json")]
            sm.close()
            shutil.rmtree(folder, ignore_errors=True)
        row = found["cases"][case] = {"steps": steps}
        if kept:
            [(name, note)] = kept
            assert note.pop("plan") == found["plans"][steps[-1]]      # the note holds the plan whole; kept once here
            row.update(note_name=name, note=note)
            if case == "change":        # as the note stood when the second call was under way: what a killed apply leaves
                cut = next(n for n in seen if [c["made"] for c in n["calls"]].count("yes") == 1)
                cut.pop("plan")
                row["cut"] = cut
    found["state"] = readings(pkg, settings, made_up, web, state, person)
    used = {c for row in found["cases"].values() for c in row["steps"]}
    found["plans"] = {k: v for k, v in found["plans"].items() if k in used}
    out.write_text(json.dumps(found))


def readings(pkg: str, settings: Any, made_up: Any, web: Any, state: Any, person: Any) -> dict[str, Any]:
    """The state folder as the version leaves it: its own sample mode's where it has one, else after a check, an answered
    Needs you item and a new bucket."""
    folder = Path(tempfile.mkdtemp())
    try:
        (folder / "old").mkdir()
        try:
            own = importlib.import_module(f"{pkg}.sample")
            sm = own.Sample(importlib.import_module(f"{pkg}.settings").Settings(
                token_file=str(folder / "t"), state_dir=str(folder / "old")), now=lambda: NOW)
            shutil.copytree(sm.folder, folder / "old", dirs_exist_ok=True)
            sm.close()
        except ModuleNotFoundError:
            sm = made_up(folder)
            s = settings(sm, folder)
            check = importlib.import_module(f"{pkg}.check").check
            result = check(sm.aws.s3, sm.aws.account_id(), s).to_dict()
            state.State(folder / "old", clock=lambda: NOW.timestamp()).save_check(
                {**result, "buckets": [{k: v for k, v in b.items() if k != "fix_plan"} for b in result["buckets"]]})
            tool = web.BucketsTool(s, sm.aws, state.State(folder / "old", clock=lambda: NOW.timestamp()), clock=lambda: NOW.timestamp())
            doc = tool.plan({"type": "s3_bucket", **copy.deepcopy(NEW)}, person)
            assert tool.apply({"plan": doc["plan"], "confirm": None}, person)["status"] == "done"
            sm.close()
        kept = state.State(folder / "old", clock=lambda: NOW.timestamp())
        kept.snooze("differs:chen-li-dev-use1-a9r4", state.UNTIL_NEXT_CHECK)
        kept.snooze("needs:made-up", "2026-12-22T15:00:00Z")
        docs = {p.name: json.loads(p.read_text()) for p in sorted((folder / "old").glob("*.json"))}
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    for b in docs.get("history.json", {}).get("buckets", {}).values():
        b["days"] = dict(sorted(b["days"].items())[-HISTORY_DAYS:])
    for b in docs.get("access-reads.json", {}).get("buckets", {}).values():
        b["days"] = dict(sorted(b["days"].items())[-5:])
    return docs


# ------------------------------------------------------------ the run by hand

def load(version: str) -> dict[str, Any]:
    """What one version wrote, exactly: see make for the checksums."""
    text = (OUT / f"{version}.json").read_text(encoding="utf-8")
    return json.loads(re.sub(r"(?<=sha256:)[0-9a-f]{8}(?: [0-9a-f]{8}){7}", lambda m: m[0].replace(" ", ""), text))


def make(version: str) -> None:
    commit = VERSIONS[version]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        tree = subprocess.run(["git", "archive", commit, "src"], cwd=ROOT, check=True, capture_output=True).stdout
        (work / "old").mkdir()
        subprocess.run(["tar", "-x", "-C", str(work / "old")], input=tree, check=True)
        shutil.copytree(ROOT / "src" / "tidewater_s3", work / "today" / "tidewater_today")
        (work / "home").mkdir()
        env = {**{k: v for k, v in os.environ.items() if not k.startswith(("TW_S3_", "BUCKETS_", "TIDEWATER_", "AWS_"))},
               "PYTHONPATH": f"{work / 'old' / 'src'}{os.pathsep}{work / 'today'}", "HOME": str(work / "home"), "TZ": "UTC",
               "TMPDIR": str(work), "PYTHONDONTWRITEBYTECODE": "1"}
        result = work / "out.json"
        subprocess.run([sys.executable, __file__, "--old", str(result), version], env=env, cwd=work, check=True)
        doc = json.loads(result.read_text())
    OUT.mkdir(parents=True, exist_ok=True)
    # One plan, case or reading a line, so a change shows where it is.
    parts = [f'"{k}": {json.dumps(doc[k])}' for k in ("version", "commit")]
    for k in ("plans", "cases", "state"):
        parts.append(f'"{k}": {{\n' + ",\n".join(f"{json.dumps(n)}: {json.dumps(v, separators=(',', ':'))}" for n, v in doc[k].items()) + "\n}")
    # A checksum can hold twelve digits in a row by chance, which the check before each save takes for an account number:
    # written in groups of eight, which loading joins again.
    text = re.sub(r"(?<=sha256:)[0-9a-f]{64}", lambda m: " ".join(re.findall(".{8}", m[0])), "{\n" + ",\n".join(parts) + "\n}\n")
    (OUT / f"{version}.json").write_text(text, encoding="utf-8")
    print(f"{version}: {len(doc['cases'])} cases, {len(doc['plans'])} plans, {len(doc['state'])} readings")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--old"]:
        import importlib.util
        old_version(Path(sys.argv[2]), sys.argv[3])
    else:
        for name in sys.argv[1:] or VERSIONS:
            make(name)
