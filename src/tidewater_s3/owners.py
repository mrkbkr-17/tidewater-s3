"""Known bucket owners, for the owner picker on the New bucket and Change forms (and `tw-s3 owners`), and the one way a
person's name is shown.

An owner is a short slug, saved in the Owner tag (and used in some buckets' names): a person's sign-in name (ana.r ->
ana-r), or a group's name. The picker offers those this tool already knows, with a readable label, so people pick rather
than retype:

- people and groups named in the settings (`owner_people`, `owner_groups`: slug -> display name);
- owners already on managed buckets, from the last check (setting `owners_from_buckets`);
- the users and groups of AWS IAM Identity Center, when `owner_directory` is on (directory.py keeps
  the list: names and sign-in names, nothing about who is in which group);
- the signed-in person (marked "you"), by the sign-in name the console sends, else by their display name.

The settings' name is used for a slug that is in both. Two people whose sign-in names make the same slug are two rows
that save the same tag; where only that tag is known, the pages show the tag itself. A typed slug is always accepted too
(the field allows other values), and is checked like before.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from typing import Any

from tidewater_toolkit.naming import short_name

from .recipe import MAX_SLUG, is_normal_name
from .settings import Settings

__all__ = ["choices", "kept_people", "known_owners", "owner_counts", "owner_names", "person_slug", "personal_start",
           "picked_tag", "plain_sign_in", "read_pick", "shown_name", "sort_key"]

# The value of a row whose tag another row has too: the tag, two hyphens and eight letters and digits of its own. The
# console marks the picked row by its value, so two rows with one value would show the first one's name for both. No
# owner has two hyphens in a row (the naming rule), so such a value is never mistaken for a typed one.
_PICK = re.compile(r"([a-z][a-z0-9-]*)--[0-9a-f]{8}")


def shown_name(name: str, sign_in: str = "", *, you: bool = False) -> str:
    """How every page and command shows a person: "Ana Ruiz (ana.r)", your own row "Ana Ruiz (ana.r, you)". Somebody
    without a display name is their sign-in name, once."""
    name = name or sign_in
    beside = [sign_in] if sign_in and sign_in.casefold() != name.casefold() else []
    beside += ["you"] if you else []
    return f"{name} ({', '.join(beside)})" if beside else name


def plain_sign_in(text: str) -> str:
    """A sign-in name fit for a label: a character that can't be seen, or an angle bracket, is a question mark. Not left
    out, as the rest could then read like somebody else's sign-in name."""
    return "".join(c if c.isprintable() and c not in "<>" else "?" for c in text.strip())


def person_slug(name: str) -> str | None:
    """A display name as an owner slug (Ana Ruiz -> ana-ruiz); None when it does not make a valid one."""
    # A sign-in without a display name names the person by their user name, often their email address. The slug starts a
    # personal bucket's suggested name, which anyone can see, so an address is cut at the @ (ana.ruiz@example.com -> ana-ruiz).
    name = short_name(name)
    # Accents folded first, so Ana García is ana-garcia (not ana-garc-a) and Émile Roy is emile-roy (not mile-roy).
    plain = "".join(c for c in unicodedata.normalize("NFKD", name or "") if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    slug = re.sub(r"^[0-9-]+", "", slug)[:MAX_SLUG].rstrip("-")
    return slug if is_normal_name(slug) else None


def personal_start(person: Any, owner: str | None) -> str | None:
    """What a personal bucket's suggested name starts with: the username, when the console sent it; else the person's own
    answer in the Owner list, so that the two match; else their name. On this machine nobody signed in: the Owner's."""
    if getattr(person, "id", "") == "local":
        return owner
    return person_slug(getattr(person, "short_name", "")) or picked_tag(owner or "") or person_slug(getattr(person, "name", ""))


def sort_key(text: str) -> str:
    """How names sort for people: case and accents ignored, so Émile sits with the Es, not after Zed."""
    plain = unicodedata.normalize("NFKD", text)
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold()


def name_table(table: Any) -> dict[str, str]:
    """A {slug: name} table with text keys and values only (a hand-edited or half-written file may hold anything)."""
    if not isinstance(table, dict):
        return {}
    return {k: v for k, v in table.items() if isinstance(k, str) and isinstance(v, str)}


def owner_counts(last_check: dict[str, Any] | None) -> dict[str, int]:
    """Owner slug -> how many managed buckets carry it, from the last check (entries of an older version have none).
    Only owners a form would take: one like "Data team", which a bucket may keep, is not offered (picking it would be
    refused)."""
    counts: dict[str, int] = {}
    result = last_check.get("result") if isinstance(last_check, dict) else None
    buckets = result.get("buckets") if isinstance(result, dict) else None
    for b in buckets if isinstance(buckets, list) else []:
        owner = b.get("owner") if isinstance(b, dict) else None
        if is_normal_name(owner):
            counts[owner] = counts.get(owner, 0) + 1
    return counts


def kept_people(table: Any) -> list[dict[str, Any]]:
    """The people of a kept Identity Center list, each {name, sign_in, tag, pick, keys} (directory.py says what they are).
    Entries of another shape are left out, as in name_table."""
    out = []
    for p in table if isinstance(table, list) else []:
        if isinstance(p, dict) and all(isinstance(p.get(k), str) for k in ("name", "sign_in", "tag", "pick")) \
                and (p["name"] or p["sign_in"]):
            keys = p.get("keys")
            out.append({**{k: p[k] for k in ("name", "sign_in", "tag", "pick")},
                        "keys": [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else []})
    return out


def _entry(tag: str, name: str, kind: str, sign_in: str = "", keys: list[str] | None = None) -> dict[str, Any]:
    return {"tag": tag, "name": name.strip(), "kind": kind, "sign_in": sign_in, "keys": keys or []}


def _listed(settings: Settings, directory: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every person and group the kept Identity Center list and the settings name, each once. Two may have the same tag."""
    kept = directory if isinstance(directory, dict) else {}
    out = [_entry(tag, name, "group") for tag, name in name_table(kept.get("groups")).items()]
    out += [_entry(p["tag"], p["name"], "person", p["sign_in"], p["keys"]) for p in kept_people(kept.get("people")) if p["tag"]]
    there: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e in out:
        there.setdefault((e["kind"], e["tag"]), []).append(e)
    for kind, table in (("group", settings.owner_groups), ("person", settings.owner_people)):
        for tag, name in name_table(table).items():
            same = there.get((kind, tag), [])
            if not same:
                out.append(_entry(tag, name, kind))
            elif len(same) == 1:        # the settings' name wins; of two people it can't be said whose name it is
                same[0]["name"] = name.strip() or same[0]["name"]
    return out


def _tag_counts(entries: list[dict[str, Any]]) -> Counter[str]:
    return Counter(e["tag"] for e in entries)


def owner_names(settings: Settings, directory: dict[str, Any] | None = None) -> dict[str, str]:
    """Owner tag -> the name shown for it, from the kept Identity Center list and the settings. A tag that fits more than
    one person or group is left out: the pages then show the tag, never a guess."""
    entries = _listed(settings, directory)
    fits = _tag_counts(entries)
    return {e["tag"]: shown_name(e["name"], e["sign_in"]) for e in entries
            if fits[e["tag"]] == 1 and (e["name"] or e["sign_in"])}


def _me(entries: list[dict[str, Any]], person_name: str, person_id: str, short_name: str) -> dict[str, Any] | None:
    """The signed-in person's entry: found among entries, else added to them. None when nothing names them."""
    if person_id == "local":
        return None
    if person_id:
        # By their sign-in name, address or user ID (kept as fingerprints only).
        from .directory import fingerprint
        key = fingerprint(person_id)
        if found := next((e for e in entries if key in e["keys"]), None):
            return found
    people = [e for e in entries if e["kind"] == "person"]
    unnamed = [e for e in people if not e["sign_in"]]       # the settings': their sign-in name is not known
    sign_in = plain_sign_in(short_name)
    if tag := person_slug(short_name):
        if found := next((e for e in people if e["sign_in"].casefold() == sign_in.casefold()), None):
            return found
        if found := next((e for e in unnamed if e["tag"] == tag), None):
            found["sign_in"] = sign_in
            return found
        entries.append(_entry(tag, person_name, "person", sign_in))
        return entries[-1]
    lowered = person_name.strip().lower()
    if not lowered:
        return None
    named = [e for e in people if e["name"].lower() == lowered]
    if found := next((e for e in named if not e["sign_in"]), None) or (named[0] if len(named) == 1 else None):
        return found
    tag = person_slug(person_name)
    if not tag:
        return None
    if found := next((e for e in unnamed if e["tag"] == tag), None):
        return found
    entries.append(_entry(tag, person_name, "person"))
    return entries[-1]


def known_owners(settings: Settings, last_check: dict[str, Any] | None = None,
                 person_name: str = "", person_id: str = "",
                 directory: dict[str, Any] | None = None, short_name: str = "") -> list[dict[str, Any]]:
    """[{value, label, kind, buckets, you}] for the picker: you first, then by label. value: the Owner tag, which two rows
    may share (choices). directory: the kept Identity Center list (directory.py), when the setting is on. short_name: the
    signed-in person's sign-in name up to any @, when the console sent it."""
    counts = owner_counts(last_check) if settings.owners_from_buckets else {}
    entries = _listed(settings, directory)
    me = _me(entries, person_name, person_id, short_name)
    fits = _tag_counts(entries)
    entries += [_entry(tag, "", "owner") for tag in counts if tag not in fits]
    rows = []
    for e in entries:
        tag, n = e["tag"], counts.get(e["tag"], 0)
        bits = [e["kind"]] if e["kind"] != "owner" else []
        if not e["sign_in"] and e["name"] not in ("", tag):
            bits.append(tag)
        if n and fits[tag] <= 1:        # whose they are is not known when the tag fits two
            bits.append(f"{n} bucket{'s' if n != 1 else ''}")
        label = shown_name(e["name"] or e["sign_in"] or tag, e["sign_in"], you=e is me) + (f" · {' · '.join(bits)}" if bits else "")
        rows.append({"value": tag, "label": label, "kind": e["kind"], "buckets": n, "you": e is me})
    rows.sort(key=lambda r: (not r["you"], sort_key(r["label"]), r["value"]))
    return rows


def choices(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    """known_owners' rows as a form's choices, in the same order. Rows that save the same tag get values of their own
    (_PICK); read_pick turns such a value into the tag again."""
    shared = Counter(r["value"] for r in rows)
    return [{"value": r["value"] if shared[r["value"]] == 1 else
             f"{r['value']}--{hashlib.sha256(r['label'].encode()).hexdigest()[:8]}", "label": r["label"]} for r in rows]


def picked_tag(value: str) -> str:
    """The Owner tag a choice of the form stands for; anything else as it is."""
    found = _PICK.fullmatch(value)
    return found[1] if found else value


def read_pick(fields: dict[str, Any]) -> dict[str, Any]:
    """A form's answers with the Owner's tag in place of the picked row's own value, also where the console filled it in
    elsewhere (the suggested bucket name, the Owner row of the tags)."""
    picked = fields.get("owner")
    if not isinstance(picked, str) or (tag := picked_tag(picked.strip())) == picked.strip():
        return fields

    def put(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace(picked.strip(), tag)
        if isinstance(value, list):
            return [put(v) for v in value]
        return {k: put(v) for k, v in value.items()} if isinstance(value, dict) else value
    return put(fields)
