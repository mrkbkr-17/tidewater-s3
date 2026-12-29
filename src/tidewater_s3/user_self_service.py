"""End user services: the buckets the signed-in person can use, for the console's page of the same name.

"What can this person open" (own_access.py) for somebody from Identity Center. Who they are comes only from the console's
signed header, which the toolkit checks and reads (serve.AwsPerson: username, None when AWS sent none, then nothing is matched by
name; groups, their groups' IDs; groups_complete). Nothing here takes a name from an address, a parameter or a body.
The answer's shape is the console's contract (its docs/console-plugins.md section 5, "End user services").

How a person is matched to AWS, each a sign-in of a role that carries their name:
- a group of theirs with a sign-in role in Settings > S3 > Groups: that role, on every bucket;
- access given here to a group of theirs, matched by the group's ID: the role that grant names, on that bucket only;
- access given to them by name (aws:userid ending in their sign-in name): any Identity Center role, as the rule says.
A group without a known role is told (unmatched_groups), as its access may be missing. Access handed out in Identity Center to the
person directly is not known to this tool and not counted.

Said and not said. A row is there only for a bucket they can use, or might: "not sure" needs a rule that names them, their group or its
role and rests on something this tool cannot check. A rule that is unsure for everybody (a policy that could not be read, say)
names no bucket. A bucket that could not be read is neither named nor counted: the answer only says it is not complete.

The buckets are read in the background and kept in memory for everybody (Kept); each person's rows are worked out from that when they
ask, and are kept nowhere. as_of is the time of the reading. A reading older than KEEP_SECONDS is made again when somebody asks; until
the new one is there, the older one answers, however old it is, and the answer says refreshing. Refresh asks with ?again=1: then a
reading older than AGAIN_SECONDS is made again too, one for everybody, so nobody can make this tool read AWS without end. AWS's own second answer (who_read.second_check) is not asked here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from tidewater_toolkit import can_use
from tidewater_toolkit.serve import AwsPerson

from . import directory as DIRECTORY
from . import levels as LEVELS
from . import own_access as OWN
from . import who_opens as OPENS
from . import who_read as READ
from .access import console_url
from .grants import grants
from .levels import NO, UNSURE, YES
from .recipe import TAG_DESCRIPTION, TAG_OWNER, PlanRefused
from .state import iso

MAX_BUCKETS = 5000
WORKERS = 8                             # buckets read at the same time
KEEP_SECONDS, RETRY_SECONDS = 300.0, 60.0       # a reading's life; the soonest another try after one that failed
AGAIN_SECONDS = 60.0                    # Refresh: a reading younger than this is fresh enough, whoever presses
READING = can_use.READING               # a state beside who_read's ready, needs_permission and failed
NETWORK = "network"                     # a reason for not sure, beside who_opens.UNSURE_KINDS
KIND = "bucket"
BY_ACCOUNT = "account"                  # where access comes from, beside the toolkit's by_name and by_group: everybody in the account has this
SHOWN_LEVEL = {"read": "read", "write": "read_write", "read-write": "read_write", "admin": "admin"}

# The words the page shows.
CANT_CHANGE = "Add, change or delete anything"
ALL_OF_IT = "Everything with the files, and change the bucket’s settings."
WHY_UNSURE = {NETWORK: "This bucket opens only from certain networks. Tidewater can’t tell which network you’ll be on."}
ONE_FOLDER, CANT_DELETE = "one folder", "can’t delete"
PARTIAL = {LEVELS.CANT_DELETE: CANT_DELETE, LEVELS.CANT_ADD: "can’t add"}
# For what is seen or opened only in part.
NAMES_ONLY, CANT_OPEN, SOME_FILES = "file names only", "can’t open files", "some files"
WHY_UNSURE |= {
    OPENS.LABEL: "This opens only if a label on you matches a label on the files. Tidewater can’t tell that ahead of time.",
    OPENS.OTHER_KEY: "The files are locked with a key whose rules Tidewater can’t read.",
    OPENS.SECOND_STEP: "This opens only after a second sign-in step. Tidewater can’t tell if you use one.",
    OPENS.PATTERN: "The rules of this bucket are written in a way Tidewater can’t follow yet."}
RULES = {OWN.OWN_RULE: "Policy", OWN.GROUP: "Policy", OWN.BUCKET_RULE: "Bucket policy", OWN.ACCESS_POINT: "Access point"}


# ------------------------------------------------------------ the reading, one for everybody

@dataclass
class Snapshot:
    """What was read of the account. state: who_read's READY, NEEDS_PERMISSION or FAILED."""

    state: str
    read_at: str = ""
    roles: dict[str, OPENS.Who] = field(default_factory=dict)
    reading: OWN.Reading = field(default_factory=OWN.Reading)
    account: str = ""


def read(aws: Any, account: str, settings: Any, state: Any, clock: Callable[[], float]) -> Snapshot:
    """The account's permissions and every bucket's rules, now. Raises nothing of AWS's."""
    begun = iso(clock())
    copy = READ.refresh(state, aws, account, settings.default_region, clock)
    if copy["state"] != READ.READY or copy.get("failed_at"):
        return Snapshot(READ.NEEDS_PERMISSION if copy["state"] == READ.NEEDS_PERMISSION else READ.FAILED)
    try:
        reading = OWN.read_buckets(aws, account, settings, MAX_BUCKETS, WORKERS)
    except Exception as e:  # noqa: BLE001 - no list of buckets: a state, never "nothing"
        return Snapshot(READ.NEEDS_PERMISSION if READ.error_code(e) in READ.REFUSED else READ.FAILED)
    if reading.ended or (reading.unread and not reading.buckets):
        return Snapshot(READ.FAILED if reading.ended or not reading.refused else READ.NEEDS_PERMISSION)
    people = OPENS.identities(copy["document"], account)[0]
    return Snapshot(READ.READY, begun, {w.name: w for w in people if w.kind == "role"}, reading, account)


@dataclass(frozen=True)
class _Held:
    """A reading with the account it was asked for: a slow question never gets the answer of another account."""

    account: str
    snapshot: Snapshot

    @property
    def state(self) -> str:
        return self.snapshot.state


class Kept(can_use.Kept):
    """The toolkit's one reading for everybody, with S3's times: the last good one answers however old it is."""

    def __init__(self, **more: Any) -> None:
        # The toolkit reads again at the age it is given, S3 only past it: a reading of exactly a minute is fresh enough.
        super().__init__(keep=KEEP_SECONDS + 0.001, again=AGAIN_SECONDS + 0.001, between=0, drop=None, show=None, name="tw-s3-self-service", **more)

    def ask(self, account: str, work: Callable[[], Snapshot], again: bool = False) -> tuple[Snapshot | None, bool]:  # type: ignore[override]
        """(the reading to answer from, None while the first is under way; whether the last try failed). again: Refresh was pressed."""
        super().ask(lambda: _Held(account, work()), account, again=again)
        state, held = self.state()
        if held is not None:
            return (held.snapshot, state == READ.FAILED) if held.account == account else (None, False)
        return (Snapshot(state) if state else None), state == READ.FAILED

    def newer(self, snapshot: Snapshot) -> bool:
        """Whether a reading after this one is under way, or came in the meantime: asking again soon gives it."""
        with self._lock:
            return self._mine is not None or (self._good is not None and self._good.snapshot is not snapshot)

    def last(self, account: str) -> Snapshot | None:
        """The last good reading, without asking AWS anything. account: the one the settings are for, or "" when they name none:
        then the account of that reading is meant (Snapshot.account)."""
        held = self.state()[1]
        return held.snapshot if held is not None and account in ("", held.account) else None


# ------------------------------------------------------------ the person's roles

def _group_roles(me: AwsPerson, snapshot: Snapshot, settings: Any, directory: dict[str, Any] | None) -> tuple[dict[str, list[str]], list[dict[str, str]]]:
    """(role name -> the person's groups that sign in with it, by ID; their groups with no known role, as the answer has them)."""
    match = (directory or {}).get("group_match") or {}
    known = {group: (settings.group_roles.get(match.get(DIRECTORY.fingerprint(group), ""), ""), DIRECTORY.group_name_for(directory, group))
             for group in me.groups}
    mine, unmatched = can_use.match_groups(me, known, snapshot.roles)
    return {role: [which for which, _ in held] for role, held in mine.items()}, unmatched


def _granted_roles(me: AwsPerson, snapshot: Snapshot, tags: dict[str, str]) -> dict[str, list[str]]:
    """The same from the access given here to a group of theirs, by the group's ID, for this bucket."""
    try:
        given = [g for g in grants(tags) if g.is_group and g.group_id in me.groups]
    except PlanRefused:         # the tags were changed by hand
        return {}
    out: dict[str, list[str]] = {}
    for g in given:
        for role in snapshot.roles.values():
            if role.name == g.sign_in_role if g.sign_in_role else OPENS.sign_in_level(role) in g.permission_sets:
                out.setdefault(role.name, []).append(g.group_id)
    return out


# ------------------------------------------------------------ one bucket

def _stranger(account: str) -> OPENS.Who:
    """A role nobody has, with no permissions: what it may do, everybody in the account may."""
    return OPENS.Who("role", "nobody", f"arn:aws:iam::{account}:role/nobody", "AROA0000000000000001", account, session="nobody")


def _settled(answer: dict[str, Any]) -> dict[str, Any]:
    """A yes that needs a certain network is not sure: nobody knows here where the person will be."""
    return {**answer, "answer": UNSURE, "unsure": NETWORK} if answer["answer"] == YES and answer["network"] else answer


def _best(found: list[dict[str, Any]]) -> dict[str, Any]:
    return max(found, key=lambda a: (NO, UNSURE, YES).index(a["answer"]))


def _readable(who: OPENS.Who) -> OPENS.Who:
    """The role with only the policies that could be read."""
    return replace(who, policies=[p for p in who.policies if OPENS.document(p[2]) != OPENS.UNREADABLE])


def answers(me: AwsPerson, bucket: OPENS.Bucket, roles: dict[str, OPENS.Who]) -> tuple[dict[str, dict[str, Any]], dict[str, Any], dict[str, Any]] | None:
    """(the five answers for this person, those of their name alone, a stranger's); None when nothing is allowed.
    roles: their groups' roles. Where those are known and give nothing, a rule that names the person is not sure: it holds only
    with another sign-in role."""
    stranger = OPENS.answers_for(_stranger(bucket.account), bucket)
    by_name = OPENS.signed_in_person(me.username, bucket)["answers"] if me.username else stranger
    each = [(who, OPENS.answers_for(replace(who, session=me.username or can_use.UNNAMED), bucket)) for who in roles.values()]
    if all(a["answer"] == NO for one in (by_name, *(e for _, e in each)) for a in one.values()):
        return None
    out: dict[str, dict[str, Any]] = {}
    for cap in LEVELS.ACTIONS:
        named = _settled(by_name[cap])
        best = _best([_settled(e[cap]) for _, e in each]) if each else named
        if best["answer"] == NO and named["answer"] != NO:
            best = {**named, "answer": UNSURE, "unsure": named["unsure"] or OPENS.PATTERN}
        if best["answer"] == UNSURE and stranger[cap]["answer"] != NO and best["reason"] not in (OPENS.OWN, OPENS.BOTH):
            best = {**best, "answer": NO}       # as unsure for everybody: no rule names this person
        elif best["answer"] == UNSURE and best["reason"] in (OPENS.OWN, OPENS.BOTH) and not any(
                OPENS.answers_for(replace(_readable(who), session=me.username or can_use.UNNAMED), bucket)[cap]["answer"] != NO for who, e in each
                if e[cap]["answer"] != NO):
            best = {**best, "answer": NO}       # only a policy of their role that could not be read: it names no bucket
        out[cap] = best
    return out, by_name, stranger


def _sources(counted: dict[str, dict[str, Any]], bucket: OPENS.Bucket, roles: dict[str, OPENS.Who], groups: dict[str, list[str]],
             by_name: dict[str, Any], stranger: dict[str, Any], names: Callable[[str], str]) -> list[dict[str, str]]:
    """Where the access comes from, never empty: the person by name, or groups of theirs, the one that gives the level first; else the
    account, when everybody in it has this. Never a group for that: leaving the group would not end it."""
    own = {cap for cap in counted if stranger[cap]["answer"] == NO}
    level = LEVELS.level_of(*(cap in counted for cap in LEVELS.FOUR))
    found: list[tuple[bool, dict[str, str]]] = []

    def add(caps: set[str], source: dict[str, str]) -> None:
        if caps and all(source != s for _, s in found):
            found.append((LEVELS.level_of(*(cap in caps for cap in LEVELS.FOUR)) != level, source))

    add({cap for cap in own if by_name[cap]["answer"] != NO}, can_use.by_name())
    for role, who in roles.items():
        plain = OPENS.answers_for(replace(who, session=""), bucket)      # what the role gives whoever signs in with it
        for which in groups[role]:
            add({cap for cap in counted if plain[cap]["answer"] != NO and (cap in own or plain[cap]["reason"] in (OPENS.OWN, OPENS.BOTH))},
                can_use.by_group(which, names(which)))
    if found:
        return [s for _, s in sorted(found, key=lambda f: f[0])]
    everybodys = all(_settled(stranger[cap])["answer"] in (YES, a["answer"]) for cap, a in counted.items())
    return [{"how": BY_ACCOUNT} if everybodys else can_use.by_name()]      # else: a rule of their role that holds for their sign-in name only


# ------------------------------------------------------------ the words

def _can(have: set[str], where: str) -> str:
    verbs = [v for cap, vs in (("list", ["see"]), ("read", ["open"]), ("add", ["add"]), ("delete", ["delete"])) if cap in have for v in vs]
    if "read" in have and not have & {"add", "delete"}:
        verbs.append("download")
    if {"add", "delete"} <= have:
        verbs.insert(verbs.index("delete"), "change")
    if "settings" in have:
        if {"list", "read", "add", "delete"} <= have and not where:
            return ALL_OF_IT
        return can_use.sentence((f"{can_use.join(verbs)} files{where}, and " if verbs else "") + "change the bucket’s settings")
    if have == {"list"}:
        return can_use.sentence(f"see the names of the files{where}")
    return can_use.sentence(f"{can_use.join(verbs)} files{where}")


def _cant(have: set[str], folder: str) -> str:
    other = "open any other folder" if folder and "read" in have else "use any other folder" if folder else ""
    writes = have & {"add", "delete"}
    if not writes and "settings" not in have:
        first = CANT_CHANGE if "read" in have else "open, add, change or delete anything"
    else:
        missing = [v for cap, v in (("read", "open"), ("add", "add"), ("delete", "delete")) if cap not in have]
        first = f"{can_use.join(missing, 'or')} files" if missing else ""
        if not first and "settings" not in have:
            first = "change the bucket’s settings" + ("" if other else " or who can use it")
    return can_use.sentence(", or ".join(filter(None, [first, other])))


def _where(counted: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """(the one folder the files are limited to, or ""; the words after "files"). A limit that is no one folder is only said to be
    there: a list of what is left out can name other people."""
    limits = {a["folder"] or ("?" if a["pattern"] else "") for cap, a in counted.items() if cap in ("read", "add", "delete")} or {
        a["folder"] or ("?" if a["pattern"] else "") for cap, a in counted.items() if cap == "list"}
    if not any(limits):
        return "", ""
    folder = limits.pop() if len(limits) == 1 else "?"
    return ("", ", only some of them") if folder == "?" else (folder, f", only in the folder {folder}")


def _small(level: str | None, partial: str, folder: str, where: str) -> str:
    return ", ".join(filter(None, [ONE_FOLDER if folder else SOME_FILES if where else "",
                                   NAMES_ONLY if level is None else CANT_OPEN if level == "write" else "",
                                   PARTIAL.get(partial, "")]))


def _technical(bucket: str, folder: str, counted: dict[str, dict[str, Any]]) -> list[str]:
    """The bucket's address and the rules that give this access: their role's policy by name, the bucket's own, an access point."""
    lines = [f"s3://{bucket}/{folder}"]
    for rule in OWN._through(list(counted.values())):
        name = rule.get("policy") or (rule.get("name") if rule["kind"] == OWN.ACCESS_POINT else "")
        lines.append(RULES[rule["kind"]] + (f": {name}" if name else ""))
    return list(dict.fromkeys(lines))


def row(me: AwsPerson, bucket: OPENS.Bucket, roles: dict[str, OPENS.Who], groups: dict[str, list[str]], tags: dict[str, str], settings: Any,
        owners: dict[str, str], my_slug: str, names: Callable[[str], str]) -> dict[str, Any] | None:
    """The bucket as this person sees it; None when they cannot use it."""
    found = answers(me, bucket, roles)
    if found is None:
        return None
    mine, by_name, stranger = found
    summary = LEVELS.summary(mine)
    status = READ.status_of({"answers": mine, **summary})
    if status == "cannot":
        return None
    sure = status == "can"
    counted = {cap: a for cap, a in mine.items() if a["answer"] == (YES if sure else UNSURE)}
    have = set(counted)
    folder, where = _where(counted)
    level, partial = (summary["level"], summary["partial"]) if sure else (summary["level_if"], summary["partial_if"])
    shown = SHOWN_LEVEL.get(level or "", "read")        # who sees file names only is told so in the small print
    small, can, cant = _small(level, partial, folder, where), _can(have, where), _cant(have, folder)
    sources = _sources(counted, bucket, roles, groups, by_name, stranger, names)
    owner = tags.get(TAG_OWNER, "")
    out: dict[str, Any] = {"key": bucket.name, "name": bucket.name, "kind": KIND, "sure": sure, "comes_from": sources,
                           "technical": _technical(bucket.name, folder, counted), "open": console_url(bucket.name, bucket.region, settings)}
    if tags.get(TAG_DESCRIPTION):
        out["description"] = tags[TAG_DESCRIPTION]
    if owner:       # a tag that fits two people has no name in owners: it is not said to be yours
        out["owner"] = {"name": owners.get(owner, owner), "you": bool(my_slug) and owner == my_slug and owner in owners}
    if sure:
        return {**out, "level": shown, "can": can, **({"small_print": small} if small else {}), **({"cant": cant} if cant else {})}
    reason = next((a["unsure"] for cap in ("read", "add", "delete", "settings", "list") if (a := mine[cap])["answer"] == UNSURE), None)
    could = ("do " if can == ALL_OF_IT else "") + can[:1].lower() + can[1:]       # that one sentence has no verb of its own
    return {**out, "why_not_sure": WHY_UNSURE.get(reason or "", WHY_UNSURE[OPENS.PATTERN]), "if_it_opens": f"{can_use.LEVELS[shown]}. You could {could}"}


def for_sign_in(snapshot: Snapshot | None, arn: str, bucket: str) -> dict[str, dict[str, Any]] | None:
    """What one AWS sign-in may do in one bucket (list, read, add, delete, settings), for the files page: arn is what AWS itself said of
    it. None when that is not known: no reading, another kind of sign-in, a role or bucket the reading does not have."""
    signed_in = re.fullmatch(r"arn:aws[a-z-]*:sts::([0-9]{12}):assumed-role/([^/]+)/(.+)", arn)
    if snapshot is None or snapshot.state != READ.READY or not signed_in or signed_in[1] != snapshot.account:
        return None
    role = snapshot.roles.get(signed_in[2])
    found = next((b for b in snapshot.reading.buckets if b.name == bucket), None)
    return OPENS.answers_for(replace(role, session=signed_in[3]), found) if role and found else None


# ------------------------------------------------------------ the answer

def nothing(state: str, account: str = "") -> dict[str, Any]:
    """An answer without a list: the state says why, so it is never read as "you can use nothing". kinds: what this tool looks for."""
    return can_use.nothing(KIND, state, account=account)


def answer(me: AwsPerson, account: str, snapshot: Snapshot, settings: Any, directory: dict[str, Any] | None,
           owners: dict[str, str], stale: bool = False) -> dict[str, Any]:
    """This person's buckets from what was read, the not sure ones first. stale: AWS did not answer now."""
    if snapshot.state != READ.READY:
        return nothing(snapshot.state, account)
    everywhere, unmatched = _group_roles(me, snapshot, settings, directory)
    my_slug = DIRECTORY.tag_for(directory, me.username)

    def names(group: str) -> str:
        return DIRECTORY.group_name_for(directory, group)

    rows = []
    reading = snapshot.reading
    for bucket in reading.buckets:
        tags = reading.tags.get(bucket.name) or {}
        groups = {role: list(ids) for role, ids in everywhere.items()}
        for role, ids in _granted_roles(me, snapshot, tags).items():
            groups[role] = list(dict.fromkeys([*groups.get(role, []), *ids]))
        found = row(me, bucket, {name: snapshot.roles[name] for name in groups}, groups, tags, settings, owners, my_slug, names)
        if found is not None:
            rows.append(found)
    rows.sort(key=lambda r: r["name"])
    return can_use.ready(KIND, me, rows, as_of=snapshot.read_at, account=account, unmatched=unmatched,
                         whole=not reading.unread and not reading.left_out, stale=stale)
