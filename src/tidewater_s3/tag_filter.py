"""Files of a listing by their tags: tw-s3 files NAME --tag KEY[=VALUE].

S3 cannot list by tag, so each file on the page is asked for its own (GetObjectTagging, one small request a file or
version, on the person's own sign-in). A tag is matched letter for letter, as S3 keeps it; when nothing matches, tags
that differ only in capitals, spaces or value are named. A file whose tags the sign-in may not read is never taken for
one without: it is counted and named, as it may match too.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable

from tidewater_toolkit.apply import error_code
from tidewater_toolkit.measure import and_words

from . import shown as NAMES
from . import tags as TAGS
from .recipe import PlanRefused
from .state import plural
from .systemtags import is_system, own, read_set

AT_ONCE = 8             # files asked about side by side
NAMED = 5               # how many files or near tags a line names before it counts the rest
REFUSED = ("AccessDenied", "403")
GONE = ("NoSuchKey", "NoSuchVersion", "404", "NotFound")
NOT_READ = "tags not read (your sign-in may not read them, or the file is gone)"


def wanted(texts: Iterable[str]) -> list[str]:
    """The tags asked for, KEY or KEY=VALUE, each once; PlanRefused for one no file could have, before S3 is asked."""
    out: list[str] = []
    for text in texts:
        text = NAMES.composed(text)
        key, _, value = text.partition("=")
        if not key.strip():
            raise PlanRefused({"tag": "give the tag's key, or key=value, like project=crm"})
        if is_system(key):
            raise PlanRefused({"tag": f"{NAMES.visible(key)}: keys starting with aws: are AWS's own and are not looked at; "
                                      "give a tag of your own"})
        # A key may hold = itself, so the text is right when any way of parting it is.
        parted = [(text, ""), *((text[:i], text[i + 1:]) for i, c in enumerate(text) if c == "=")]
        if all(TAGS.pair_problem(k, v) for k, v in parted):
            raise PlanRefused({"tag": str(TAGS.pair_problem(key, value))})
        if text not in out:
            out.append(text)
    if len(out) > TAGS.MAX_OBJECT_TAGS:
        raise PlanRefused({"tag": f"a file has at most {TAGS.MAX_OBJECT_TAGS} tags and this asks for {len(out)} together; "
                                  "ask for fewer"})
    return out


def _has(tags: dict[str, str], want: str) -> bool:
    """KEY: the tag with any value. KEY=VALUE: exactly that value; KEY= the empty one."""
    return want in tags or any(f"{k}={v}" == want for k, v in tags.items())


def _matches(tags: dict[str, str] | None, wants: list[str]) -> bool:
    return tags is not None and all(_has(tags, w) for w in wants)


def _loose(text: str) -> str:
    return " ".join(NAMES.plain_spaces(text).casefold().split())


def _near(found: list[dict[str, str]], wants: list[str]) -> list[str]:
    """Tags there are whose key is the one asked for but for capitals, spaces or the value."""
    missed = [w for w in wants if not any(_has(t, w) for t in found)]
    keys = {_loose(part) for w in missed for part in (w, w.partition("=")[0])}
    return sorted({f"{k}={v}" if v else k for t in found for k, v in t.items() if _loose(k) in keys})


def narrow(client: Any, bucket: str, owner: str, doc: dict[str, Any], wants: list[str]) -> None:
    """Keeps the page's files that have every tag asked for (with versions: those with a version that has them all), gives
    each file or version its tags, and says in tag_filter what was looked at. Folders have no tags: they are left out."""
    files = doc["files"]
    rows = [(f["key"], v["version_id"], v) for f in files for v in f["versions"]] if doc["versions"] else \
        [(f["key"], "", f) for f in files]

    def read(row: tuple[str, str, dict[str, Any]]) -> tuple[dict[str, str] | None, str]:
        key, version_id, entry = row
        if entry.get("deleted"):
            return None, "marker"       # a delete marker holds nothing
        try:
            answer = client.get_object_tagging(Bucket=bucket, Key=key, ExpectedBucketOwner=owner,
                                               **({"VersionId": version_id} if version_id else {}))
            return own(read_set(answer.get("TagSet"))), "read"
        except Exception as e:
            if error_code(e) in REFUSED:
                return None, "refused"
            if error_code(e) in GONE:
                return None, "gone"
            raise

    how: dict[str, list[str]] = {}
    with ThreadPoolExecutor(AT_ONCE) as pool:
        for (key, _, entry), (tags, state) in zip(rows, pool.map(read, rows)):
            entry["tags"] = tags
            how.setdefault(key, []).append(state)

    def all_tags(f: dict[str, Any]) -> list[dict[str, str]]:
        return [e["tags"] for e in (f["versions"] if doc["versions"] else [f]) if e["tags"] is not None]

    kept = [f for f in files if any(_matches(t, wants) for t in all_tags(f))]
    keys = {f["key"] for f in kept}
    rest = [f for f in files if f["key"] not in keys]
    doc["tag_filter"] = {
        "asked": wants, "looked_at": len(files), "matched": len(kept),
        "no_tags": sum("refused" not in how[f["key"]] and "gone" not in how[f["key"]] and not any(all_tags(f)) for f in rest),
        "not_read": [f["key"] for f in rest if "refused" in how[f["key"]]],
        "gone": sum("gone" in how[f["key"]] and "refused" not in how[f["key"]] for f in rest),
        "folders_left_out": len(doc["folders"]),
        "near": [] if kept else _near([t for f in files for t in all_tags(f)], wants)}
    doc.update({"files": kept, "folders": [], "folder_marker": None, "count": len(kept)})


def _shown(text: str) -> str:
    """A tag as shown: in quotes when a space would blur where it ends."""
    said = NAMES.visible(text)
    return json.dumps(text, ensure_ascii=False) if any(c.isspace() for c in said) else said


def _some(items: list[str]) -> str:
    return and_words(map(_shown, items), most=NAMED, commas_only=True)


def row_words(tags: dict[str, str] | None, wants: list[str]) -> str:
    """One file's or version's tags: those asked for, and how many others it has."""
    if tags is None:
        return NOT_READ
    if not tags:
        return "no tags"
    hits = [f"{k}={v}" if v else k for k, v in tags.items() if any(_has({k: v}, w) for w in wants)]
    others = len(tags) - len(hits)
    if not hits:
        return f"{others} other tag" + ("" if others == 1 else "s")
    return ("tag " if len(hits) == 1 else "tags ") + ", ".join(map(_shown, hits)) + (
        f" and {others} other" + ("" if others == 1 else "s") if others else "")


def lines(doc: dict[str, Any]) -> list[str]:
    """Under a listing: how many files had the tags, and what could not be told."""
    f = doc.get("tag_filter")
    if not f:
        return []
    asked, n = " and ".join(map(_shown, f["asked"])), f["looked_at"]
    out = []
    if not n:
        out.append("There is no file on this page to look at for tags.")
    elif f["matched"]:
        out.append(f"{f['matched']} of {plural(n, 'file')} on this page {'has' if f['matched'] == 1 else 'have'} {asked}.")
    elif f["no_tags"] == n:
        out.append(f"No file on this page has any tags ({plural(n, 'file')} looked at).")
    elif len(f["not_read"]) < n:
        who = "No file whose tags could be read" if f["not_read"] else "No file on this page"
        out.append(f"{who} has {asked} ({plural(n, 'file')} looked at"
                   + (f", {f['no_tags']} without any tags" if f["no_tags"] else "") + ").")
    if f["near"]:
        out.append(f"Tags are matched letter for letter. Close to it on this page: {_some(f['near'])}.")
    if f["not_read"]:
        missing = ("s3:GetObjectVersionTagging, which no tw-s3 grant gives" if doc["versions"] else
                   "s3:GetObjectTagging, which of the tw-s3 grants only admin gives")
        out.append(f"Your sign-in may not read the tags of {plural(len(f['not_read']), 'file')}, so "
                   f"{'it' if len(f['not_read']) == 1 else 'they'} may match too: {_some(f['not_read'])}. Reading them takes "
                   f"{missing}; ask the bucket's owner.")
    if f["gone"]:
        out.append(f"{plural(f['gone'], 'file')} went away while the tags were read.")
    if f["folders_left_out"]:
        many = f["folders_left_out"] != 1
        out.append(f"Files inside the {f['folders_left_out']} folder{'s' if many else ''} here were not looked at; name "
                   f"{'a' if many else 'the'} folder to look in it.")
    return out
