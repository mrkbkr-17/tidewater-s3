"""Choose a bucket you already have: the list, the page that says why one can't be managed, the form, and the words of the plan.

Pages as data, drawn by the console with its own parts. The list is a part of the kept check at a time (unmanaged.py) and asks AWS
nothing. The form, and Look again on a reason's page, read one bucket's settings and tags; never its files. Nothing here changes AWS:
the form ends in the plan of change.plan_adopt, which somebody confirms.

The addresses stand under the Buckets tab's own, behind "-", which is too short to be a bucket's name.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from urllib.parse import quote

from tidewater_toolkit import pages as P

from . import acl as ACL
from . import as_found as AS_FOUND
from . import lifecycle as LIFECYCLE
from . import new_form as NEW
from . import tags as TAGS
from . import unmanaged as U
from .apply import files_go, old_versions_go
from .change import _plain_sensitivity, locate
from .grants import policy_statements
from .openness import open_to_anyone, statement_meaning
from .plan import Plan
from .recipe import TAG_MANAGED_BY, TAG_OWNER, TAG_PROJECT, BucketRequest, PlanRefused, build_plan, is_normal_name, may_keep_name
from .region_off import is_off
from .settings import NEVER, NEVER_WORD, Settings
from .verify import describe, error_code

UNDER = "buckets/-/choose"
PAGE = f"/v1/pages/{UNDER}"
FORM = "s3_bucket_adopt"
CHOOSE = "Choose a bucket"
SETTINGS = "Settings > Amazon S3"     # where one, several or all buckets are chosen
LOOK_AGAIN, ANOTHER, CONTINUE = "Look again", "Choose another bucket", "Continue"
TITLE, FORM_TITLE = "Which bucket?", "Manage a bucket you already have"
CHANGES_NOTHING = "Choosing one changes nothing yet."
READ = "Tidewater read its settings and tags. It can't open your files."
ONLY_TAGS, SETTINGS_TOO = "tags", "settings"
MODE_LABEL = "What may Tidewater change now?"
UNDO_TAGS = "You can stop managing it at any time. Tidewater's own tags are then removed."
UNDO_ALL = "You can stop managing it at any time. The settings then stay as they are; deleted files don't come back."
ENVIRONMENT_KEYS = ("Environment", "environment", "Env", "env", "ENV")     # the usual other spellings
REFUSED_CODES = frozenset({"AccessDenied", "AllAccessDisabled", "403"})


def made(created: str | None) -> str:
    """"made in March 2023", or "" when S3 gave no day."""
    try:
        return f"made in {date.fromisoformat(created or ''):%B %Y}"
    except ValueError:
        return ""


def where(r: dict[str, Any]) -> str:
    """The bucket's region and when it was made, as far as they are known."""
    return ", ".join(filter(None, (r.get("region"), made(r.get("created")))))


def why(r: dict[str, Any]) -> str:
    """The line in the list that says why a bucket can't be managed; "" when it can."""
    return {U.OTHER_TOOL: f"Another tool manages it: {r.get('managed_by', '')}", U.REFUSED: "Tidewater doesn't have permission",
            U.REGION_OFF: "Its region is turned off", U.OLD_ACCESS: "It has old access tags from Tidewater"}.get(r["reason"], "")


def reason(r: dict[str, Any]) -> tuple[str, str, list[str]]:
    """(title, why, what you can do) of a bucket that can't be managed."""
    region = r.get("region") or "its region"
    if r["reason"] == U.OTHER_TOOL:
        by = r.get("managed_by", "")
        return ("Another tool manages this bucket",
                f"Its ManagedBy tag says {by}. If two tools change one bucket, each undoes the other's work.",
                [f"Leave it with {by}. You don't have to do anything.",
                 f"Or move it: take the bucket out of {by}, remove its ManagedBy tag in AWS, then choose the “Look again” button."])
    if r["reason"] == U.REFUSED:
        return ("Tidewater doesn't have permission",
                "A rule on this bucket keeps Tidewater out. So Tidewater can't see its settings or tags.",
                ["Ask the person who made the bucket if Tidewater may read it.",
                 "In AWS, open the bucket, then Permissions, then Bucket policy. Look for a rule with “Deny”.",
                 "Change that rule so it lets the Tidewater role in, then choose the “Look again” button."])
    if r["reason"] == U.REGION_OFF:
        return ("This bucket's region is turned off",
                f"The bucket is in {region}. AWS doesn't answer questions about a bucket in a region that is turned off.",
                ["Leave it. The files stay in AWS.",
                 "Or turn the region on in AWS: open your account menu, choose Account, then AWS Regions. Then choose the “Look again” button."])
    return ("This bucket has old access tags from Tidewater",
            "They say who was given access earlier. Some people may still have it.",
            ["In AWS, open the bucket, then Permissions, then Bucket policy. Check who has access.",
             "Then open Properties, then Tags, and remove the tags that start with TwGrant.", "Then choose Look again."])


# ------------------------------------------------------------ the Buckets page

def link() -> dict[str, Any]:
    """settings: the console opens Settings, Amazon S3, where one, several or all are chosen; a console that doesn't know the key opens the list."""
    return {"key": "choose", "label": CHOOSE, "open": PAGE, "in_place": True, "settings": True}


def none_yet() -> dict[str, Any]:
    """What a Buckets page with no managed bucket says when there are others in the account. Only while the list is empty: the console reads
    the page again every few seconds until it has a bucket (empty_next)."""
    return {"empty": "Tidewater doesn't manage any buckets yet",
            "empty_next": {"text": f"Make one with New bucket, or choose buckets you already have in {SETTINGS}.", "link": SETTINGS}}


# ------------------------------------------------------------ Which bucket?

def _to(name: str) -> str:
    return f"{PAGE}/{quote(name, safe='')}"


def _row(r: dict[str, Any]) -> dict[str, Any]:
    name, no = r["bucket"], why(r)
    if no:
        return {**P.row(name, name, where(r), "attention", open=_to(name)), "line": no}
    return P.row(name, name, where(r), "idle",
                 action=P.action("choose", CONTINUE, form=f"/v1/forms/{FORM}?bucket={quote(name, safe='')}"))


def picker(found: dict[str, Any], words: str, after: str, look: dict[str, Any] | None) -> dict[str, Any]:
    """The list. found: unmanaged.search's answer. look: the link that starts a check, where this person may."""
    rows = [_row(r) for r in found["rows"]]
    if found["state"] == "never":
        empty = "Tidewater hasn't looked for your buckets yet."
    elif found["state"] == "old":
        empty = "Tidewater hasn't made this list yet."
    else:
        empty = f'No bucket has "{words}" in its name or region.' if words else "There is no other bucket in this account."
    if found["state"] != "ok":
        empty += " Choose Look again." if look else " The next nightly check does."
    page = P.list_page(TITLE, rows, line=CHANGES_NOTHING, empty=empty)
    last = found["found"] - found["more"]
    q = f"q={quote(words, safe='')}" if words else ""

    def address(*parts: str) -> str:
        asked = "&".join(filter(None, parts))
        return PAGE + (f"?{asked}" if asked else "")

    page["paged"] = {"source": PAGE,
                     "search": {"key": "q", "value": words, "placeholder": f"Search {found['unmanaged']:,} buckets"},
                     "total": found["found"], "from": last - len(rows) + 1 if rows else 0, "to": last,
                     **({"previous": address(q)} if after else {}),
                     **({"next": address(q, f"after={quote(found['next'], safe='')}")} if found["next"] else {})}
    page["noun"] = {"one": "bucket", "many": "buckets"}
    page["links"] = [{"key": "back", "label": "All buckets", "open": "/v1/pages/buckets", "in_place": True}, *([look] if look else [])]
    return page


def cannot(r: dict[str, Any]) -> dict[str, Any]:
    """The page of one bucket of the list: why it can't be managed, or that it can."""
    name = r["bucket"]
    links = [{"key": "again", "label": LOOK_AGAIN, "open": f"{_to(name)}?again=1", "in_place": True},
             {"key": "another", "label": ANOTHER, "open": PAGE}]
    if r["reason"] == U.NONE:
        return {**P.detail(name, [P.fact("Where", where(r))], status="You can choose this bucket now.", tone="ok", details=name,
                           actions=[_row(r)["action"]]), "links": links}
    title, because, steps = reason(r)
    # A card opened from the list has the bucket's name as its title, so the reason stands in the status too.
    facts = [P.fact("Bucket", name), P.fact("Why", because),
             *(P.fact("What you can do" if n == 0 else f"Step {n + 1}", s) for n, s in enumerate(steps)),
             P.fact("So far", "Nothing was changed.")]
    return {**P.detail(title, facts, status=title, tone="attention"), "links": links}


# ------------------------------------------------------------ one bucket, read now

def look(aws: Any, s: Settings, account: str, r: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(the bucket's row as it is now, its settings or None when it can't be chosen). r: the kept row. Two kinds of refusal are
    reasons of the list; any other trouble is raised."""
    name, region = r["bucket"], r.get("region") or ""
    try:
        region, client = locate(aws.s3, s, name, account)
        found = describe(client, name, account)
    except PlanRefused as e:
        if error_code(e.__cause__) in REFUSED_CODES if e.__cause__ else False:
            return U.row(name, region, r.get("created"), U.REFUSED), None
        raise
    except Exception as e:
        code = error_code(e)
        if code in REFUSED_CODES:
            return U.row(name, region, r.get("created"), U.REFUSED), None
        if is_off(code, region):
            return U.row(name, region, r.get("created"), U.REGION_OFF), None
        raise
    row = U.by_tags(name, region, r.get("created"), found["tags"])
    return row, found if row["reason"] == U.NONE else None


# ------------------------------------------------------------ the settings that don't match

def _target(s: Settings, account: str, name: str, region: str) -> Plan | None:
    """What a bucket here gets, whoever owns it: only its settings are looked at."""
    try:
        return build_plan(BucketRequest("owner", "", s.default_environment or s.environments[0], _plain_sensitivity(s), NEVER, region,
                                        scope="personal"), s, account, name=name)
    except (PlanRefused, IndexError):
        return None


def _own_statements(found: dict[str, Any], expected: dict[str, Any]) -> tuple[list[str], bool]:
    """(the names of its access rules that go, whether it already refuses connections that aren't secure)."""
    ours = {x["Sid"]: statement_meaning(x) for x in expected["policy"]["Statement"]}
    there = policy_statements(found.get("policy"))
    meanings = [statement_meaning(x) for x in there]
    names = [str(x["Sid"]) if x.get("Sid") else f"statement {i + 1}" for i, x in enumerate(there)
             if statement_meaning(x) not in ours.values()]
    return names, all(m in meanings for m in ours.values())


def _open(found: dict[str, Any]) -> bool:
    """Whether a rule lets everybody in and nothing on the bucket stops it."""
    block = found.get("public_access_block") or {}
    return not block.get("RestrictPublicBuckets") and any(open_to_anyone(x) for x in policy_statements(found.get("policy")))


def differ(target: Plan, found: dict[str, Any]) -> list[str]:
    """The settings of a bucket nobody manages yet that don't match the rules, one sentence each."""
    exp, out = target.expected, []
    if found.get("public_access_block") != exp["public_access_block"]:
        out.append("It is open to the public." if _open(found) else "Public access isn't blocked.")
    rules, secure = _own_statements(found, exp)
    out += [f"It has an access rule of its own: {n}." for n in rules]
    have, want = LIFECYCLE.rules_in(found.get("lifecycle")), LIFECYCLE.rules_in(exp["lifecycle"])
    out += [f"It has a cleanup rule of its own: {n}." for n in have if n not in want]
    if found.get("versioning") != "Enabled":
        out.append("Replaced and deleted files are gone at once.")
    elif not any(r.get("old_version_days") for r in have.values()):
        out.append("Old copies are kept for ever, and you pay for them.")
    if not any(r.get("unfinished_upload_days") for r in have.values()):
        out.append("Unfinished uploads are never removed.")
    if not secure:
        out.append("It also accepts connections that aren't secure.")
    if found.get("encryption") != exp["encryption"]:
        out.append("New files aren't encrypted the way your settings say.")
    if found.get("object_ownership") != exp["object_ownership"]:
        out.append("Old-style permissions (ACLs) are switched on.")
    if any(r.get("transitions") for r in want.values()) and not any(r.get("transitions") for r in have.values()):
        out.append("Files don't move to cheaper storage.")
    if exp.get("logging") and not found.get("logging"):
        out.append("There is no log of who opens files.")
    return out


# ------------------------------------------------------------ the form

def _environment(tags: dict[str, str], s: Settings) -> tuple[str, str]:
    """(the answer its tags give, the line under the field)."""
    for key in ENVIRONMENT_KEYS:
        if value := tags.get(key):
            if value in s.environments:
                return value, f"From its {key} tag."
            return "", f"Its tag says {value}, which is not on your list."
    return "", "Where it is used."


def stop_words(found: dict[str, Any], acl: dict[str, Any]) -> str:
    """Why its settings can't be changed until something is done in AWS; "" when nothing is in the way."""
    from .change import acl_words, MFA_WORDS
    return MFA_WORDS if found.get("mfa_delete") else acl_words(acl)


def project_field(projects: list[str], other: dict[str, Any], default: str = "", help: str = "What it is for.",
                  personal: tuple[str, str] | None = None) -> dict[str, Any]:
    """The Project question: a project in use, or a new one. personal: the value and label of "just for you", for one bucket."""
    first = [{"value": personal[0], "label": personal[1]}] if personal else []
    known = [p for p in dict.fromkeys([*projects, *([default] if default else [])]) if not personal or p != personal[0]]
    return P.field("project", "Project", "choice", required=True, default=default or None, allow_other=True, pattern=NEW.PROJECT_PATTERN,
                   choices=[*first, *known], help=help) | {"other": other, "missing": "Pick a project.", "wrong": NEW.PROJECT_WRONG}


def environment_field(s: Settings, default: str = "", help: str = "Where it is used.") -> dict[str, Any]:
    """The Environment question, from the environments in the settings."""
    return P.field("environment", "Environment", "choice", choices=s.environments, required=True, default=default or None,
                   help=help) | {"missing": "Pick an environment."}


def form(s: Settings, account: str, r: dict[str, Any], found: dict[str, Any], *, owner: dict[str, Any], projects: list[str],
         other: dict[str, Any], personal: tuple[str, str], retention: list[dict[str, str]], client: Any) -> dict[str, Any]:
    """The form, filled from the bucket's own tags. owner: the usual Owner field. personal: the Personal choice's value and label."""
    name, tags = r["bucket"], found["tags"]
    mine = tags.get(TAG_OWNER, "")
    if may_keep_name(mine):
        known = any(c["value"] == mine for c in owner.get("choices", []))
        if known or owner.get("allow_other") or owner["kind"] == "text":
            owner = {**owner, "default": mine, "help": "From its Owner tag."}
            if not is_normal_name(mine):        # one like "Data team" may stay, but only this bucket has it: not in the usual list
                if owner["kind"] == "text":
                    owner.pop("pattern", None)
                else:
                    owner["choices"] = [*owner["choices"], {"value": mine, "label": mine}]
    project = tags.get(TAG_PROJECT, "")
    if not may_keep_name(project):
        project = ""
    environment, said = _environment(tags, s)
    rules = TAGS.rules(s, strict=False)
    values = {k: tags.get(k, "") for k in rules.required}
    for k, v in values.items():         # a value that is not on the list is picked again
        rule = rules.get(k)
        if v and rule is not None and rule.values and v not in rule.values:
            values[k] = ""
    owner = {"help": "Who is responsible for it.", **owner} if owner.get("help", "").startswith("From its") else {**owner, "help": "Who is responsible for it."}
    field = NEW.ask_first(TAGS.tag_field(s, label=NEW.TAGS_LABEL, current=values,
                                         help="Owner, Project and Environment are saved as tags too."), rules)
    if field.get("ask_first"):
        field["hint_first"] = field["hint_first"].replace("on every bucket", "in every tool")
    rest = [k for k in tags if k not in values and k not in TAGS.tool_keys(s) and not TAGS.hidden_tag(k)]
    if rest:
        field["hint"] += f" Tags it has now stay as they are: {', '.join(rest)}."
    target = _target(s, account, name, r["region"])
    if target is not None:
        try:
            TAGS.check_room_to_manage({**tags, **target.expected["tags"], AS_FOUND.TAG: ""})
        except PlanRefused as e:
            field["hint"] = f"{e.problems['tags']} {field['hint']}"
    stop = stop_words(found, ACL.read_acl(client, name, account, found))
    points = differ(target, found) if target is not None else []
    only = {"field": "mode", "values": [SETTINGS_TOO]}
    fields = [
        {**owner, "missing": "Pick an owner."},
        project_field(projects, other, project, "From its Project tag." if project else "What it is for.", personal),
        environment_field(s, environment, said),
        field,
        P.field("mode", MODE_LABEL, "choice", required=True, default=ONLY_TAGS, help=stop or None, choices=[
            {"value": ONLY_TAGS, "label": "Only its tags", "suggested": True,
             "line": "Recommended. Everything that uses the bucket keeps working. You can change the settings later."},
            {"value": SETTINGS_TOO, "label": "Its settings too", **({"disabled": True} if stop else {}),
             "line": "The bucket gets the same rules as a new one. This can stop things that use it now. You see each change first."}])
        | {"drawn": "cards"},
        P.field("retention", "Delete files after", "choice", choices=retention, required=True,
                default=NEVER_WORD if s.never_delete else None) | {"only_when": only},
        P.field("personal", "Personal", "hidden", default=personal[0]),
    ]
    doc = P.form(FORM_TITLE, fields, submit_label=CONTINUE, plan={"type": "s3_bucket", "action": "adopt", "bucket": name},
                 line=f"{name}. {READ}")
    line = f"{name}: {where(r)}. The name stays the same. {READ}"
    return {**doc, "look": NEW.LOOK,
            "promise": {"line": line, "more": "See the settings that don't match your rules" if points else "What does Tidewater read?",
                        "points": points or ["Its settings match your rules."]}}


def fields_of(fields: dict[str, Any], s: Settings) -> dict[str, Any]:
    """The form's answers as the plan has always taken them: only_tags in place of the question, and the sensitivity nobody is asked."""
    if "mode" not in fields:
        return fields
    if fields["mode"] not in (ONLY_TAGS, SETTINGS_TOO):
        raise PlanRefused({"mode": "Pick Only its tags or Its settings too."})
    out = {k: v for k, v in fields.items() if k != "mode"}
    if fields["mode"] == ONLY_TAGS:
        return {**{k: v for k, v in out.items() if k != "retention"}, "only_tags": "yes"}
    return {"sensitivity": _plain_sensitivity(s), **out}


# ------------------------------------------------------------ the plan, and what is said when it is done

DANGER = ("Public access is blocked.", "This access rule is removed:", "These access rules are removed:", "This cleanup rule is removed:",
          "These cleanup rules are removed:", "Files are deleted after", "Old copies are deleted after", "Old-style permissions (ACLs)", "These statements of the bucket policy")
SETTING = ("Old copies are kept for", "Unfinished uploads are removed", "Only secure connections (HTTPS)", "New files are encrypted",
           "Files move to cheaper storage", "A log of who opens files")


def plan_page(plan: Plan, notes: list[str], s: Settings) -> tuple[dict[str, Any], list[str]]:
    """The Check page: what it shows beside the steps, and the notes left to the technical details."""
    before, after = (plan.before or {}).get("tags") or {}, plan.expected.get("tags") or {}
    if before.get(TAG_MANAGED_BY) in s.marks and AS_FOUND.TAG not in before:
        return {}, []           # managed already, and its tags are written again: the usual plan card
    later, only = AS_FOUND.TAG in before, bool(plan.request.get("only_tags"))
    bad = [n for n in notes if n.startswith(DANGER)]
    fine = [n for n in notes if n.startswith(SETTING)]
    left = [n for n in notes if n not in bad and n not in fine]
    own = {k for k in after if k in ("ManagedBy", "DataSensitivity", "RetentionDays", "Scope", "Folders") or TAGS.hidden_tag(k)}
    changed = [(k, v) for k, v in after.items() if k not in own and before.get(k) != v]
    adds = [(k, after[k].capitalize() if k == "RetentionDays" else after[k]) for k in after if k in own and before.get(k) != after[k]]
    kept = [k for k, v in after.items() if k not in own and before.get(k) == v]
    goes = files_go(plan) or old_versions_go(plan)
    stays = [*(["all its settings, access and rules"] if only else []),
             "its name, its region and every file" + (", except what is listed above" if goes else ""),
             *([f"its other tags: {', '.join(kept)}"] if kept else []), "all your other buckets"]
    points = [*bad, *fine]
    if changed:
        points.append("Tags that change: " + "; ".join(
            f"{k}: {before[k]} becomes {v}" if k in before else f"{k}: {v}" for k, v in changed) + ".")
    if adds:
        points.append("Tags Tidewater adds for itself: " + "; ".join(f"{k}: {v}" for k, v in adds) + ".")
    if gone := [k for k in before if k not in after]:
        points.append(f"Tags that are removed: {', '.join(gone)}.")
    points += ["What stays the same: " + "; ".join(stays) + ".", UNDO_TAGS if only else UNDO_ALL]
    copies = not only and (plan.before or {}).get("versioning") != "Enabled"
    page = {"title": "Check the changes" if later else "Check before Tidewater manages it",
            "lead": ("Nothing has changed yet. Only the bucket's tags change. Everything that uses the bucket keeps working." if only else
                     f"Nothing has changed yet. This changes the bucket's {'' if later else 'tags and '}settings."
                     + (" The points at the top can stop something or delete files." if bad else "")),
            "cost": ("Tidewater costs nothing. Old copies are stored too, so storage can cost a little more." if copies else
                     "This costs nothing extra."),
            "good_title": "What changes",
            "good_to_know": points,
            "chosen": [{"label": "Bucket name", "value": plan.bucket, "name": True}, *({"label": k, "value": v} for k, v in (*changed, *adds) if v)]}
    if goes:
        page["confirm_warning"] = {"title": "This can stop something or delete files", "line": "Deleted files don't come back."}
    return page, left


def stop_page(plan: Plan, notes: list[str]) -> dict[str, Any]:
    """The Check page of Stop managing: what goes, what stays, and the bucket's name."""
    from .stop_managing import NOTHING_ELSE
    return {"title": "Stop managing this bucket?", "lead": NOTHING_ELSE, "good_title": "What goes and what stays",
            "good_to_know": [n for n in notes if n != NOTHING_ELSE],
            "chosen": [{"label": "Bucket name", "value": plan.bucket, "name": True}]}


def done(plan: Plan) -> str:
    """What is said when it is done: the words of the drawn Done and Stopped pages."""
    if plan.action != "adopt":
        return "Tidewater no longer manages this bucket. The bucket and its files are still in AWS."
    if AS_FOUND.TAG in ((plan.before or {}).get("tags") or {}):
        return "The settings are changed. The bucket now matches your rules."
    out = "Tidewater now manages this bucket. "
    if plan.request.get("only_tags"):
        n = plan.request.get("as_found") or 0
        out += "Its tags are saved. Nothing else changed."
        if n:
            out += (f" {'1 setting does' if n == 1 else f'{n} settings do'}n't match your rules. You can look at "
                    f"{'it' if n == 1 else 'them'} on the bucket's page, whenever you want.")
    else:
        out += "Its tags and settings are saved."
    return out + " Its size and cost show after the next check, tonight."
