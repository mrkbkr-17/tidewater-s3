"""Storage class moves and the Storage card: resolved rules are kept in the TwTransitions tag.

A spec is "[folder=]STEP[+STEP...]", each STEP "CLASS:DAYS" (days after the object was written), or a preset
name. Classes go one way only (S3's lifecycle waterfall): Standard-IA, Intelligent-Tiering, Glacier Instant,
Glacier Flexible, Deep Archive. Prices are us-east-1 list prices, for estimates only.
"""
import re

from tidewater_toolkit.money import dollars

from . import prices as PRICES
from .settings import TAG_VALUE_MAX

TIERS = {"STANDARD_IA": "StandardIAStorage", "INTELLIGENT_TIERING": "IntelligentTieringFAStorage",
         "GLACIER_IR": "GlacierInstantRetrievalStorage", "GLACIER": "GlacierStorage",
         "DEEP_ARCHIVE": "DeepArchiveStorage"}
ORDER = tuple(TIERS)                       # S3 only moves objects down this list
LABELS = {"STANDARD_IA": "Standard-IA", "INTELLIGENT_TIERING": "Intelligent-Tiering",
          "GLACIER_IR": "Glacier Instant", "GLACIER": "Glacier Flexible", "DEEP_ARCHIVE": "Deep Archive"}
# Days S3 bills an object for in the class at least (removed or moved on sooner: billed the rest anyway).
MIN_DAYS = {"STANDARD_IA": 30, "INTELLIGENT_TIERING": 0, "GLACIER_IR": 90, "GLACIER": 90, "DEEP_ARCHIVE": 180}
# Lifecycle transition requests, dollars per 1,000 objects moved (once per step).
MOVE_FEE = {"STANDARD_IA": 0.01, "INTELLIGENT_TIERING": 0.01, "GLACIER_IR": 0.02, "GLACIER": 0.03,
            "DEEP_ARCHIVE": 0.05}
READING = {"STANDARD_IA": "reading costs $0.01 per GB",
           "INTELLIGENT_TIERING": "no fee to read; an object read moves back to the frequent tier",
           "GLACIER_IR": "reading costs $0.03 per GB",
           "GLACIER": "objects must be restored before reading (minutes to 12 hours; about $0.01 per GB), and stay readable for the days asked for",
           "DEEP_ARCHIVE": "objects must be restored before reading (12 to 48 hours; about $0.02 per GB), and stay readable for the days asked for"}
IT_MONITOR_PER_1000 = 0.0025               # Intelligent-Tiering monitoring, per 1,000 objects of 128 KB+ a month
SMALL_KB = 128
# Built in, whatever the settings' presets: "smart" is where new buckets start.
BUILTIN_PRESETS = {"smart": "INTELLIGENT_TIERING:0"}
NONE_WORDS = ("off", "standard", "none")
STEP_RE = re.compile("[0-9]{1,5}")


def preset(value, presets):
    """A preset's steps, or the value itself."""
    return presets.get(value) or BUILTIN_PRESETS.get(value) or value


def parse_chain(value):
    """((CLASS, DAYS), ...) from "CLASS:DAYS[+CLASS:DAYS...]", or ValueError in plain words."""
    steps = []
    for part in str(value).split("+"):
        tier, _, raw = part.strip().partition(":")
        if tier not in TIERS or not STEP_RE.fullmatch(raw):
            raise ValueError(f"choose {', '.join(TIERS)} followed by :DAYS (whole days); join steps with +")
        days = int(raw)
        if days < 1 and tier != "INTELLIGENT_TIERING":
            raise ValueError(f"{tier} needs at least 1 day (only INTELLIGENT_TIERING may start at 0)")
        if tier == "STANDARD_IA" and days < 30:
            raise ValueError("Standard IA needs at least 30 days")
        if steps:
            last_tier, last_days = steps[-1]
            if ORDER.index(tier) <= ORDER.index(last_tier):
                raise ValueError(f"{tier} cannot follow {last_tier}: S3 moves objects only to colder classes "
                                 f"({' > '.join(ORDER)})")
            if days <= last_days:
                raise ValueError("each step needs more days than the one before")
            if last_tier == "STANDARD_IA" and days < last_days + 30:
                raise ValueError("S3 keeps objects in Standard IA at least 30 days before the next step")
        steps.append((tier, days))
    return tuple(steps)      # at most one step per class: each step must be colder than the one before


def chain_text(steps):
    """The steps as text, CLASS:DAYS joined by +, as settings and the bucket's tag hold them."""
    return "+".join(f"{t}:{d}" for t, d in steps)


def split(spec):
    """(folder, steps) of a resolved spec."""
    folder, _, value = spec.rpartition("=")
    return folder, parse_chain(value)


def overlap_problem(one, two):
    """Two sets of moves, each (prefix, steps), that cover the same files: the words name both, with the fix."""
    (outer, outer_steps), (inner, inner_steps) = sorted((one, two), key=lambda s: len(s[0]))
    if outer == inner:
        return (f"two sets of storage moves cover the same files: {outer or 'the whole bucket'} has both "
                f"{chain_text(outer_steps)} and {chain_text(inner_steps)}; keep one of them")
    if not outer:
        return ("two sets of storage moves cover the same files: the whole bucket's moves already cover every folder "
                f"({chain_text(outer_steps)}), and {inner} has its own ({chain_text(inner_steps)}); set "
                "one of the two to standard (no moves) first")
    return (f"two sets of storage moves cover the same files: {outer} has {chain_text(outer_steps)}, and {inner} inside it "
            f"has {chain_text(inner_steps)}; set one of the two to standard (no moves) first")


def resolve(specs, presets, retention, expiries, folder_pattern):
    """The requested moves, checked and in one form. Refused: two sets for the same files, moves at or after the expiry, and
    more than a tag can hold."""
    result = []
    taken = []
    for spec in specs:
        folder, _, value = spec.rpartition("=")
        if "=" in spec and (len(folder) > 60 or not folder_pattern.fullmatch(folder) or ":" in folder):
            raise ValueError("use folder=CLASS:DAYS or CLASS:DAYS for the bucket")
        prefix = folder + "/" if folder else ""
        steps = parse_chain(preset(value, presets))
        for other, others in taken:
            if prefix.startswith(other) or other.startswith(prefix):
                raise ValueError(overlap_problem((other, others), (prefix, steps)))
        taken.append((prefix, steps))
        days = steps[-1][1]
        if days >= retention:
            raise ValueError(f"transition must come before expiry: objects expire after {retention} days, so "
                             f"they cannot move after {days}; choose fewer days or keep objects longer")
        for name, expiry in expiries:
            if expiry and days >= expiry and prefix.startswith(name + "/"):
                raise ValueError(f"transition must come before expiry: folder {name} expires objects after "
                                 f"{expiry} days, so {'they' if name == folder else f'those in {prefix}'} cannot move after "
                                 f"{days}; choose fewer days or keep the folder's objects longer")
        result.append((folder + "=" if folder else "") + chain_text(steps))
    if len(" ".join(result)) > TAG_VALUE_MAX:
        raise ValueError("transition list exceeds the 256 character tag limit")
    return tuple(sorted(result))


def rules(specs):
    """The lifecycle rules S3 takes for these moves, one for each folder."""
    for spec in specs:
        folder, steps = split(spec)
        yield {"ID": "transition:" + (folder or "/"), "Status": "Enabled",
               "Filter": {"Prefix": folder + "/" if folder else ""},
               "Transitions": [{"StorageClass": t, "Days": d} for t, d in steps]}


def only_smart(rules_):
    """Every move in these lifecycle rules goes to Intelligent-Tiering (no restore, no read fee)."""
    return all(t["StorageClass"] == "INTELLIGENT_TIERING" for r in rules_ for t in r.get("Transitions") or ())


def describe_spec(spec):
    """'Whole bucket: Intelligent-Tiering from day 0', 'logs/: Standard-IA after 30 days, then ...'."""
    folder, steps = split(spec)
    words = ", then ".join(
        f"{LABELS[t]} {'from day 0' if d == 0 else f'after {d} days'}" for t, d in steps)
    return f"{folder + '/' if folder else 'Whole bucket'}: {words}"


def _price(reading, storage_type):
    """The list price of one storage type in the bucket's region (the Overview's reading names it), as the Overview's
    cost estimate prices it; us-east-1's without a reading."""
    return PRICES.rate((reading or {}).get("region") or PRICES.DEFAULT_REGION, storage_type)


def _per_gb(tier, reading):
    """(Standard's price, the saving per GB-month of moving to tier) in the bucket's region."""
    std = _price(reading, "StandardStorage")
    target = _price(reading, "IntelligentTieringAIAStorage" if tier == "INTELLIGENT_TIERING" else TIERS[tier])
    return std, None if std is None or target is None else max(0.0, std - target)


def ceiling(rule, reading):
    """The monthly saving ceiling in dollars for one rule, or None without storage numbers."""
    _, per_gb = _per_gb(rule["Transitions"][-1]["StorageClass"], reading)
    gb = (reading or {}).get("standard_gb")
    return None if gb is None or per_gb is None else max(gb * per_gb, 0.0)


def saving_sentence(rule, reading):
    """One plain sentence: 'Could save up to $0.79 a month.' The maths is savings() (the card's details)."""
    prefix = rule["Filter"]["Prefix"]
    who = f"{prefix} could" if prefix else "Could"
    top = ceiling(rule, reading)
    if top is None and (reading or {}).get("standard_gb") is not None:
        return "Monthly saving not known yet."
    if top is None:
        return f"{who} save money; how much shows once the Overview has storage numbers."
    if not (reading or {}).get("standard_gb"):
        return f"{who} save nothing yet: nothing is in Standard now."
    if top < 0.005:
        return f"{who} save less than a cent a month."
    return f"{who} save up to ${top:,.2f} a month."


def _gb(gb):
    """2,000,000 GB, 12.5 GB, 0.0001 GB: never in e-notation."""
    if gb >= 100:
        return f"{gb:,.0f} GB"
    return f"{gb:,.4f}".rstrip("0").rstrip(".") + " GB" if gb else "0 GB"


def _dollars(amount):
    """$1,234.50, or 'less than a cent' (never $0.00 for a cost that is there)."""
    return dollars(amount, tiny="less than a cent")


def savings(rule, reading):
    """The saving's maths for one rule: per GB, a ceiling from the Overview's numbers, and the move fee."""
    steps = [(t["StorageClass"], t["Days"]) for t in rule["Transitions"]]
    prefix = rule["Filter"]["Prefix"]
    gb = (reading or {}).get("standard_gb")
    objects = (reading or {}).get("objects")
    where = prefix or "Whole bucket"
    path = ", then ".join(f"{LABELS[t]} after {d} days" if d else f"{LABELS[t]} at once" for t, d in steps)
    tier = steps[-1][0]
    std, per_gb = _per_gb(tier, reading)
    if per_gb is None or (tier == "INTELLIGENT_TIERING" and _price(reading, "IntelligentTieringIAStorage") is None):
        line = f"{where} to {path}. Monthly saving not known yet."
        per_gb = None
    elif tier == "INTELLIGENT_TIERING":
        line = (f"{where} to {path}. S3 moves each object by use: unread 30 days costs "
                f"${_price(reading, 'IntelligentTieringIAStorage')}/GB-month, unread 90 days "
                f"${_price(reading, 'IntelligentTieringAIAStorage')}, read objects ${std} (as Standard).")
        unread = "if nothing is read for 90 days"
    else:
        line = f"{where} to {path}. Saves ${per_gb:.5f} per eligible Standard GB a month."
        unread = "if all of it qualifies"
    if per_gb is not None and gb is not None:
        line += (f" Overview ceiling ${max(gb * per_gb, 0.0):,.2f}/month {unread}: {_gb(gb)} in Standard "
                 f"({reading.get('standard_day', 'last reading')}).")
    elif per_gb is not None:
        line += " Monthly saving unknown until the Overview has storage numbers."
    if prefix:
        line += " Folder size unknown: the ceiling is the bucket's."
    fee = sum(MOVE_FEE[t] for t, _ in steps)
    if isinstance(objects, int) and objects:
        line += (f" Moving costs ${fee:.2f} per 1,000 objects once (about {_dollars(objects * fee / 1000)} for "
                 f"{objects:,} {'object' if objects == 1 else 'objects'} at most)")
        if tier == "INTELLIGENT_TIERING":
            line += f"; monitoring at most {_dollars(objects * IT_MONITOR_PER_1000 / 1000)} a month"
        line += "."
    else:
        line += f" Moving costs ${fee:.2f} per 1,000 objects, once."
    return line


def catches(spec, retention, folder_expiry=None, old_version_days=None, lock_days=0):
    """What the move costs that the saving line does not show, in plain words."""
    folder, steps = split(spec)
    where = f"{folder}/" if folder else "this bucket"
    end = folder_expiry or retention
    out = [f"Objects under {SMALL_KB} KB stay in Standard (S3 does not move them unless asked; for small objects "
           "a move costs more than it saves)."]
    for i, (tier, days) in enumerate(steps):
        last = i + 1 == len(steps)
        nxt = end if last else steps[i + 1][1]
        held = nxt - days
        # Versioning is always on: an object that expires becomes an old version and stays in its class (billed)
        # for old_version_days more, so S3's minimum is measured to the old version's removal, not the expiry.
        kept = held + (old_version_days or 0) if last else held
        if MIN_DAYS[tier] and kept < MIN_DAYS[tier]:
            if not last:
                said = f"moved on {held} days after reaching {LABELS[tier]}"
            elif old_version_days:
                said = (f"removed {kept} days after reaching {LABELS[tier]} (they expire after {held} days and are "
                        f"kept {old_version_days} more as earlier versions)")
            else:
                said = f"removed {held} days after reaching {LABELS[tier]}"
            out.append(f"In {where}, objects are {said}, but S3 bills {LABELS[tier]} for at least "
                       f"{MIN_DAYS[tier]} days.")
        if MIN_DAYS[tier] and old_version_days is not None and old_version_days < MIN_DAYS[tier]:
            out.append(f"An object replaced or deleted while in {LABELS[tier]} becomes an earlier version, kept "
                       f"{old_version_days} days; S3 still bills it for {MIN_DAYS[tier]} days in {LABELS[tier]}.")
        out.append(f"{LABELS[tier]}: {READING[tier]}.")
    if any(t == "INTELLIGENT_TIERING" for t, _ in steps):
        out.append(f"Intelligent-Tiering adds ${IT_MONITOR_PER_1000} a month per 1,000 objects of {SMALL_KB} KB or "
                   "more; its archive tiers stay off unless turned on (Archive tiers).")
    out.append("Earlier versions stay in the class they were in when replaced; moves apply to current objects.")
    if lock_days and old_version_days is not None and lock_days > old_version_days:
        out.append(f"Object lock keeps each version {lock_days} days, so earlier versions stay that long, not "
                   f"{old_version_days}.")
    return out
