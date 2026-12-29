"""What a person asked for, checked before AWS is asked anything.

Bucket names, folders (prefixes), tags, ARNs, account numbers, regions and network ids that could never be right are
refused here, by the command line (cli.py) and the console's service (web.py) alike, before the tool even asks AWS whose
sign-in it has. Each part's own checks are used, in its own words; what needs the bucket or the account to be judged (is
the role in this account, is the folder there) is still judged where it was.

tests/test_input_fuzz.py walks every flag and every form, so a new one without its check here fails by name.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from . import access_points as AP
from . import events as EVENTS
from . import files as FILES
from . import malware as MALWARE
from . import network as NET
from . import replication as REPLICATION
from . import tables as TABLES
from . import tag_filter as TAG_FILTER
from . import tag_list as TAG_LIST
from . import tags as TAGS
from . import transitions as MOVES
from .express_name import is_express
from .change import check_name
from .grants import Grant, principals_for
from .recipe import (MAX_FOLDER_LEN, MAX_TAG_VALUE, BucketRequest, PlanRefused, check_request, chosen_name_problem, name_problem,
                     parse_folder, picked_name_problems)
from .settings import FOLDER_SPEC_RE, Settings

# Stands in for the signed-in account, which is not known yet: only for checking how something is written.
ANY_ACCOUNT = "0" * 12
ACCOUNT_RE = re.compile(r"[0-9]{12}")
# Buckets made in us-east-1 before March 2018 can have capitals and underscores. The file commands, which work on a
# person's own buckets, still take those names; everything else never did.
OLD_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,253}[A-Za-z0-9]")


def account_number(value: Any) -> None:
    """Refuse what is not an AWS account number."""
    if not isinstance(value, str) or not ACCOUNT_RE.fullmatch(value):
        raise PlanRefused({"account_id": "must be 12 digits"})


def file_bucket(name: str) -> None:
    """A bucket name for the file commands (files, get, put ...)."""
    if not re.search(r"[A-Z_]", name) or not OLD_NAME_RE.fullmatch(name) or ".." in name:
        check_name(name)


def file_words(key: str = "", folder: str = "") -> None:
    """File and folder names S3 could never hold."""
    if key:
        FILES.check_key(key)
    if folder:
        FILES.check_prefix(FILES.clean_prefix(folder))


def file_tags(bucket: str, texts: Iterable[str]) -> list[str]:
    """--tag of tw-s3 files: tags a file could have, each once."""
    asked = TAG_FILTER.wanted(texts)
    if asked and is_express(bucket):
        raise FILES.FilesRefused("Files in a directory bucket cannot have tags: leave out --tag. Nothing was asked of S3.")
    return asked


def agree_to_pay(bucket: str, owner: str) -> None:
    """--agree-to-pay OWNER: the account that owns the bucket. Checked before any call, as it lets S3 charge for one."""
    if not owner:
        return
    if not ACCOUNT_RE.fullmatch(owner):
        raise FILES.FilesRefused("--agree-to-pay takes the account that owns the bucket: give its twelve digits. Nothing was asked of S3.")
    if is_express(bucket):
        raise FILES.FilesRefused("A directory bucket cannot be Requester Pays: leave out --agree-to-pay. Nothing was asked of S3.")


def grant(principal: str, mode: str, folder: str = "", point: str = "") -> None:
    """Refuse a grant whose person, level, folder or access point cannot be right."""
    for one in principals_for(principal, ANY_ACCOUNT):
        Grant.parse(one, mode, folder)
    if point:
        AP.check_full(point)


def access_point(do: str, point: str, folder: str = "", vpc: str = "") -> None:
    """Refuse an access point's name, folder or VPC that cannot be right. A new point has a short name, one that is there its full one."""
    if do == "add":
        AP.check_short(point)
        AP.check_folder(folder)
        AP.check_vpc(vpc)
    else:
        AP.check_full(point)


def notify(target: str, folder: str = "") -> None:
    """Refuse a target or folder for notifications that cannot be right."""
    EVENTS.target_parts(target)
    EVENTS.check_folder(folder)


def scan(folder: str = "") -> None:
    """Refuse a folder for malware scanning that cannot be right."""
    MALWARE.check_folder(folder)


def replicate(destination: str, folder: str = "", account: str = "") -> None:
    """Refuse a destination, account or folder for copies that cannot be right."""
    REPLICATION.check_destination(destination)
    if account and not ACCOUNT_RE.fullmatch(account):
        raise PlanRefused({"account": "a twelve-digit account number"})
    if destination != REPLICATION.OFF:
        REPLICATION.check_folder(folder)


def tiering(folder: str = "") -> None:
    """Refuse a folder for archive tiers that cannot be right."""
    REPLICATION.check_folder(folder)


def network(choice: str, vpce: Any = (), vpc: Any = ()) -> None:
    """Refuse a network rule whose choice, VPC endpoints or VPCs cannot be right."""
    NET.check_request(choice, vpce, vpc)


def table_bucket(settings: Settings, do: str, name: str = "", region: str = "", **kw: Any) -> None:
    """Refuse a request for a table bucket that cannot be right, by the rules of what is asked for."""
    if do in TABLES.DOS:
        TABLES.check_request(do, settings, name, region, **kw)
        return
    if do == "show" and (problem := TABLES.name_problem(name)):
        raise PlanRefused({"name": f"{name!r}: {problem}"})
    if region and (problem := TABLES.region_problem(region, settings)):
        raise PlanRefused({"region": problem})


def storage(settings: Settings, folder: str, value: str | None) -> None:
    """One scope of the Storage card: a folder (or the whole bucket) and its moves; None leaves them as they are."""
    if value is None:
        return
    # A folder going back to no moves is still a folder: any preset stands in for the moves.
    value = "smart" if value in MOVES.NONE_WORDS else value
    moves(settings, [f"{folder}={value}" if folder else value])


def moves(settings: Settings, specs: Iterable[str]) -> None:
    """Refuse moves to other storage classes that are not written as the tool reads them."""
    specs = tuple(specs)
    if specs == ("off",):
        return
    try:     # how long the bucket keeps files is not known yet, so only how the moves are written is checked
        MOVES.resolve(specs, settings.transition_presets, settings.max_retention_days * 1000, [], FOLDER_SPEC_RE)
    except ValueError as e:
        raise PlanRefused({"transitions": str(e)}) from e


def _written(settings: Settings, given: dict[str, Any], tags: dict[str, str] | None = None) -> dict[str, str]:
    """Problems of the fields given, with stand-ins for the ones the bucket's own tags will fill. An owner or project given
    follows the naming rule, unless the bucket has it already. tags: the bucket's own, as they were kept."""
    given = {k: v for k, v in given.items() if v not in (None, "", (), 0)}
    stand_ins = dict(owner="abc", purpose="", environment=TAG_LIST.environments(settings)[0], sensitivity=settings.sensitivities[0],
                     retention_days=settings.max_retention_days)
    if given.get("scope") == "project" and "project" not in given:
        given = {k: v for k, v in given.items() if k != "scope"}
    req = BucketRequest(**{**stand_ins, **given})
    problems = picked_name_problems(req, tags or {})
    try:
        check_request(req, settings, existing=True)
    except PlanRefused as e:
        problems.update({k: v for k, v in e.problems.items() if k in given})
    if problems:
        return problems
    if "environment" in given and (why := TAG_LIST.problem(given["environment"], settings)):      # picked now, so from the list
        return {"environment": why}
    return {}


def change(settings: Settings, *, owner: str | None = None, description: str | None = None,
           add_folders: Iterable[str] = (), remove_folders: Iterable[str] = (), transitions: Iterable[str] = (),
           set_tags: Any = None, own_tags: Any = None, remove_tags: Iterable[str] = ()) -> None:
    """Refuse a change with a value that could never be right, every such value named at once."""
    problems = _written(settings, {"owner": (owner or "").strip(), "description": description})
    for spec in add_folders:
        try:
            name, _ = parse_folder(spec)
        except ValueError:
            problems["folders"] = f"{spec!r} is not a folder like landing or landing=30"
            continue
        if len(name) > MAX_FOLDER_LEN:
            problems["folders"] = f"folder {name!r} is longer than {MAX_FOLDER_LEN} characters; use a shorter name"
    for raw in remove_folders:
        name = str(raw).strip().strip("/")
        if len(name) > MAX_TAG_VALUE or not FOLDER_SPEC_RE.fullmatch(name):     # kept in the Folders tag, so never longer
            problems["folders"] = f"there is no folder {name!r} to remove"
    try:
        if set_tags:
            TAGS.check(TAGS.parse(TAGS.drawn_rows(set_tags)), settings)
        if own_tags is not None:
            TAGS.check_possible(TAGS.parse(own_tags))
        for key in remove_tags:
            TAGS.check_removable(key, settings)
    except PlanRefused as e:
        problems.update(e.problems)
    if problems:
        raise PlanRefused(problems)
    moves(settings, transitions)


def adopt(settings: Settings, req: BucketRequest, tags: dict[str, str] | None = None) -> None:
    """Refuse an adoption with a value that could never be right, every such value named at once. tags: the bucket's own as
    they were last read, as it may keep an owner or project like "Data team"; change.plan_adopt looks at them as they are now."""
    if problems := _written(settings, {k: getattr(req, k) for k in BucketRequest.__dataclass_fields__}, tags):
        raise PlanRefused(problems)


def new(settings: Settings, req: BucketRequest, name: str = "", kind: str = "general",
        tag_problems: dict[str, str] | None = None) -> None:
    """A new bucket's request, its typed name and (the form's) tag problems, every one said at once."""
    problems: dict[str, str] = {}
    try:
        region = check_request(req, settings).region
    except PlanRefused as e:
        problems = dict(e.problems)
    else:
        if name and settings.account_regional_names and kind != "express":
            # As recipe.build_plan completes it, with the account not known yet.
            problem = name_problem(name if name.endswith("-an") else f"{name}-{ANY_ACCOUNT}-{region}-an", True)
        else:
            problem = chosen_name_problem(name) if name else None
        if problem:
            problems["name"] = problem
    problems.update(tag_problems or {})
    if problems:
        raise PlanRefused(problems)
