"""CORS: one fixed, safe CORS shape per managed bucket, so a web app can reach it from a browser.

The tool keeps the whole CORS configuration of a managed bucket as one rule (ID tw-s3-cors):
origins listed by name, methods from a fixed shape (GET/HEAD to read, PUT to upload; never POST or
DELETE), a fixed header list, ETag exposed (for multipart uploads). "*" as an origin only when the
setting cors_any_origin allows it, and then the name must be typed back. CORS never makes a
private bucket public: every request still needs a signature the bucket's own policies accept.
"""

from __future__ import annotations

import re
from typing import Any

from tidewater_toolkit.measure import and_words

from .change import bucket_tags, locate
from .openness import as_list
from .plan import Call, Plan, same
from .recipe import PlanRefused, TAG_MANAGED_BY
from .verify import error_code

RULE_ID = "tw-s3-cors"
SHAPES = {"read": ("GET", "HEAD"), "upload": ("PUT",), "read-upload": ("GET", "PUT", "HEAD")}
CHOICES = (*SHAPES, "off")
# The shapes in plain words, for a plan's notes (the exact methods are in its Details).
SHAPE_WORDS = {"read": "Reading", "upload": "Uploading", "read-upload": "Reading and uploading"}
ALLOWED_HEADERS = ("Authorization", "Content-Type", "Content-MD5", "x-amz-*")
EXPOSE_HEADERS = ("ETag",)
ANY = "*"
ANY_WEBSITE = "any website"
SHOWN = 5   # rules, and websites of one rule, named in a line; the plan's JSON has them all
MAX_ORIGINS = 20
S3_METHODS = ("GET", "PUT", "HEAD", "POST", "DELETE")   # the only methods S3 CORS takes
DEFAULT_PORTS = {"https": 443, "http": 80}   # a browser leaves these out of its Origin header
# https://host[:port], or http:// for this machine only (a web app run locally while it is built).
ORIGIN_RE = re.compile(r"https://[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+(:[0-9]{1,5})?"
                       r"|https?://(localhost|127\.0\.0\.1)(:[0-9]{1,5})?", re.ASCII)


def check_origins(origins: list[str] | tuple[str, ...], settings: Any) -> list[str]:
    """The origins as S3 stores them (lower case, no trailing slash), or PlanRefused."""
    out: list[str] = []
    for raw in origins:
        origin = str(raw).strip().lower().removesuffix("/")
        if not origin:
            continue
        if origin == ANY:
            if not settings.cors_any_origin:
                raise PlanRefused({"origins": "name each website (https://app.example.com); "
                                              "any origin (*) needs the setting cors_any_origin"})
        else:
            origin = _origin(origin, raw)
        if origin not in out:
            out.append(origin)
    if ANY in out and len(out) > 1:
        raise PlanRefused({"origins": "* already means every website; give it alone"})
    if len(out) > MAX_ORIGINS:
        raise PlanRefused({"origins": f"at most {MAX_ORIGINS} websites"})
    return out


def _origin(origin: str, raw: Any) -> str:
    """One website as a browser sends it in its Origin header: S3 matches that text exactly, so the default
    port is left out (https://host:443 is https://host) and a port is written without leading zeros."""
    if not ORIGIN_RE.fullmatch(origin):
        raise PlanRefused({"origins": f"{raw!r}: use https://host or https://host:port "
                                      "(http:// only for localhost), with no path or wildcard"})
    scheme, rest = origin.split("://", 1)
    host, _, port = rest.partition(":")
    if not port:
        return origin
    number = int(port)
    if not 1 <= number <= 65535:
        raise PlanRefused({"origins": f"{raw!r}: a port is 1 to 65535"})
    return f"{scheme}://{host}" if number == DEFAULT_PORTS[scheme] else f"{scheme}://{host}:{number}"


def own_rule(r: dict[str, Any]) -> bool:
    """A rule this tool made and nobody changed by hand: its ID, one of the fixed shapes, the fixed headers,
    and only named websites (or * alone). A rule with the tool's ID but edited by hand counts as made by hand."""
    origins = list(r.get("AllowedOrigins") or ())
    methods = sorted(r.get("AllowedMethods") or (), key=str)
    return (r.get("ID") == RULE_ID and any(methods == sorted(m) for m in SHAPES.values())
            and sorted(r.get("AllowedHeaders") or (), key=str) == sorted(ALLOWED_HEADERS)
            and sorted(r.get("ExposeHeaders") or (), key=str) == sorted(EXPOSE_HEADERS)
            and bool(origins) and (origins == [ANY] or all(ORIGIN_RE.fullmatch(str(o)) for o in origins)))


def rule(origins: list[str], shape: str, max_age: int) -> dict[str, Any]:
    """The one rule this tool writes, in S3's own names."""
    return {"ID": RULE_ID, "AllowedOrigins": list(origins), "AllowedMethods": list(SHAPES[shape]),
            "AllowedHeaders": list(ALLOWED_HEADERS), "ExposeHeaders": list(EXPOSE_HEADERS),
            "MaxAgeSeconds": max_age}


def cors_rules(client: Any, bucket: str, account: str) -> list[dict[str, Any]]:
    """The bucket's CORS rules as S3 returns them; [] when it has none."""
    try:
        got = client.get_bucket_cors(Bucket=bucket, ExpectedBucketOwner=account)
    except Exception as e:
        if error_code(e) == "NoSuchCORSConfiguration":
            return []
        raise
    return list(got.get("CORSRules") or [])


def origin_reach(origin: Any) -> str:
    """What a wildcard in an allowed origin lets in: "any website", "any website under example.com", "any port" or
    "http or https"; "" without a wildcard. S3 puts any text where the * is, so only what follows it limits who owns the website:
    https://*.example.com stays under example.com, but https://app.example.com* also takes
    https://app.example.com.other.example, and https://*example.com takes https://notexample.com."""
    before, star, after = str(origin).lower().partition("*")
    if not star:
        return ""
    if re.fullmatch(r"[a-z]+://[^/:*]+:[0-9]*", before) and re.fullmatch(r"[0-9]*", after):
        return "any port"
    if re.fullmatch(r"s?://[^/]+", after) and before in ("", "http"):
        return "http or https"
    under = re.fullmatch(r"[^.:/]*\.([a-z0-9_-]+(?:\.[a-z0-9_-]+)+)(?::[0-9]+)?", after)
    return f"any website under {under[1]}" if under else ANY_WEBSITE


def _widest_first(reach: str) -> int:
    return 0 if reach == ANY_WEBSITE else 1 if reach else 2


def _origins_text(origins: list[Any]) -> str:
    """The allowed origins, wildcards first and in words, at most SHOWN of them. Empty ones are left out: a rule
    with no origin at all reads "no website" instead of a blank."""
    origins = [o for o in origins if str(o)]
    if not origins:
        return "no website"
    found = sorted(((str(o), origin_reach(o)) for o in origins), key=lambda f: _widest_first(f[1]))
    text = ", ".join(f"{reach} ({o})" if reach else o for o, reach in found[:SHOWN])
    return text + (f" and {len(found) - SHOWN:,} more" if len(found) > SHOWN else "")


def _bad_methods(r: dict[str, Any]) -> list[str]:
    """Methods S3 CORS does not take, as the rule writes them, once each."""
    out: list[str] = []
    for method in as_list(r.get("AllowedMethods")):
        if isinstance(method, str) and method not in S3_METHODS and method not in out:
            out.append(method)
    return out


def _bad_headers(r: dict[str, Any]) -> list[str]:
    """Allowed or exposed headers S3 would not take (empty, or more than one *), as plain words."""
    out: list[str] = []
    for key in ("AllowedHeaders", "ExposeHeaders"):
        for header in as_list(r.get(key)):
            if not isinstance(header, str):
                said = "a header that is not text"
            elif not header:
                said = "an empty header"
            elif header.count("*") > 1:
                said = f"{header} (more than one *)"
            else:
                continue
            if said not in out:
                out.append(said)
    return out


def _rule_label(r: dict[str, Any]) -> str:
    """Who made the rule, plus anything in it S3 would refuse, in plain words."""
    parts = []
    if not own_rule(r):
        parts.append("changed by hand" if r.get("ID") == RULE_ID else "not made by this tool")
    if bad := _bad_methods(r):
        parts.append(f"S3 does not take {and_words(bad)} as a method")
    if bad := _bad_headers(r):
        parts.append(f"S3 does not take {and_words(bad)}")
    return "; ".join(parts)


def describe_cors(rules: list[dict[str, Any]]) -> str:
    """For the bucket page: like "read from https://app.example.com". Wildcards are said in words; of many rules
    the first SHOWN are named, those with wildcards before the others; a method or header S3 would refuse is said."""
    if not rules:
        return "off"
    by_methods = {tuple(sorted(v)): k for k, v in SHAPES.items()}
    shown = rules
    if len(rules) > SHOWN:
        shown = sorted(rules, key=lambda r: min((_widest_first(origin_reach(o)) for o in as_list(r.get("AllowedOrigins"))),
                                                default=2))[:SHOWN]
    parts = []
    for r in shown:
        methods = [str(m) for m in as_list(r.get("AllowedMethods"))]
        shape = by_methods.get(tuple(sorted(methods)), "/".join(methods) or "nothing")
        label = _rule_label(r)
        parts.append(f"{shape} from {_origins_text(as_list(r.get('AllowedOrigins')))}"
                     + (f" ({label})" if label else ""))
    text = "; ".join(parts)
    return text if len(rules) <= SHOWN else f"{len(rules)} rules: {text}; and {len(rules) - SHOWN} more"


def cors_warning(rules: list[dict[str, Any]]) -> str:
    """One line when a wildcard lets in websites nobody named; "" when every website is named."""
    reaches = [{origin_reach(o) for o in as_list(r.get("AllowedOrigins"))} - {""} for r in rules]
    anyone = sum(ANY_WEBSITE in found for found in reaches)
    wild = anyone or sum(bool(found) for found in reaches)
    if not wild:
        return ""
    where = "" if len(rules) == 1 else f" ({wild} of {len(rules)} rules)"
    return (f"Wildcard: any website may ask{where}. CORS alone makes nothing public, but name the websites if you can."
            if anyone else f"Wildcard: addresses not named one by one may ask{where}.")


WRITES = ("PUT", "POST", "DELETE")
NEVER_MADE = ("POST", "DELETE")   # no shape of this tool has them


def _takes_sign_in(r: dict[str, Any]) -> bool:
    """Whether a rule lets any website send sign-in details. S3 answers a lone * without allowing credentials, so there it
    takes an allowed Authorization header; any other wildcard (https://*) is answered with the website's own address and
    "credentials allowed", which makes it the wider of the two."""
    wide = [str(o).strip() for o in as_list(r.get("AllowedOrigins")) if origin_reach(o) == ANY_WEBSITE]
    if any(o != ANY for o in wide):
        return True
    return bool(wide) and any(_header_allows(h, "authorization") for h in as_list(r.get("AllowedHeaders")))


def _header_allows(pattern: Any, header: str) -> bool:
    before, star, after = str(pattern).lower().partition("*")
    return (len(header) >= len(before) + len(after) and header.startswith(before) and header.endswith(after)
            if star else before == header)


def cors_risks(rules: list[dict[str, Any]], settings: Any) -> list[str]:
    """What is wider than it should be, a sentence each: any website with sign-in details or with methods that write, and
    POST or DELETE from a website that is named. Empty when nothing is. The tool's own rule for any website is
    left out while the setting cors_any_origin allows it: somebody chose it."""
    looked = [r for r in rules if not (settings.cors_any_origin and own_rule(r))]
    sign_in, any_writes, named = 0, [], []
    bad_methods, bad_headers = [], []
    method_rules = header_rules = 0
    for r in looked:
        methods = {str(m).upper() for m in as_list(r.get("AllowedMethods"))}
        anyone = any(origin_reach(o) == ANY_WEBSITE for o in as_list(r.get("AllowedOrigins")))
        sign_in += _takes_sign_in(r)
        if anyone and methods & set(WRITES):
            any_writes.append(methods & set(WRITES))
        elif not anyone and methods & set(NEVER_MADE):
            named.append(methods & set(NEVER_MADE))
        if found := _bad_methods(r):
            method_rules += 1
            bad_methods += [m for m in found if m not in bad_methods]
        if found := _bad_headers(r):
            header_rules += 1
            bad_headers += [h for h in found if h not in bad_headers]

    def where(n: int) -> str:
        return "" if len(rules) == 1 else f" ({n} of {len(rules):,} rules)"

    def listed(found: list[set[str]]) -> str:
        return " and ".join(", ".join(m for m in WRITES if any(m in f for f in found)).rsplit(", ", 1))

    out = []
    if sign_in:
        out.append(f"Any website may send requests with sign-in details{where(sign_in)}: name the websites.")
    if any_writes:
        out.append(f"Any website may send {listed(any_writes)} requests, which change files{where(len(any_writes))}: name the "
                   "websites.")
    if named:
        out.append(f"Websites may send {listed(named)} requests{where(len(named))}, which this tool never allows: leave out what "
                   "the web app does not use.")
    if bad_methods:
        out.append(f"Rules name a method S3 does not take{where(method_rules)}: {and_words(bad_methods)}. "
                   "S3 CORS takes GET, PUT, HEAD, POST and DELETE.")
    if bad_headers:
        out.append(f"Rules name a header S3 does not take{where(header_rules)}: {and_words(bad_headers)}. "
                   "A header cannot be empty and may have at most one *.")
    return out


def show_doc(bucket: str, region: str, rules: list[dict[str, Any]], settings: Any) -> dict[str, Any]:
    """`tw-s3 cors NAME` with no shape (and --json): the bucket's CORS rules as S3 holds them, every one whole, with the
    bucket page's words for them, its wildcard warning and what is too wide. Reads only; nothing is planned."""
    return {"bucket": bucket, "region": region, "cors_rules": [dict(r) for r in rules], "words": describe_cors(rules),
            "warning": cors_warning(rules), "risks": cors_risks(rules, settings)}


def _rule_lines(number: int, r: dict[str, Any]) -> list[str]:
    """One rule in full: who made it, its methods, every website (a wildcard said in words), headers and how long
    browsers keep the answer. Nothing is cut: the command line is where all of it can be read."""
    def listed(key: str) -> str:
        return ", ".join(str(v) if str(v) else "(empty)" for v in as_list(r.get(key)))

    label = _rule_label(r)
    made = "made by this tool" if own_rule(r) else label
    name = f" {r['ID']}" if r.get("ID") else ""
    lines = [f"  Rule {number}{name} ({made})", f"    Methods: {listed('AllowedMethods') or 'none'}"]
    origins = [str(o) for o in as_list(r.get("AllowedOrigins")) if str(o)]
    lines.append(f"    Websites: {len(origins)}" if len(origins) > 1 else "    Websites:" + ("" if origins else " none"))
    if len(origins) == 1:
        lines[-1] += " " + _origin_words(origins[0])
    else:
        lines += [f"      {_origin_words(o)}" for o in origins]
    if r.get("AllowedHeaders"):
        lines.append(f"    Headers a website may send: {listed('AllowedHeaders')}")
    if r.get("ExposeHeaders"):
        lines.append(f"    Headers a website may read: {listed('ExposeHeaders')}")
    if r.get("MaxAgeSeconds") is not None:
        lines.append(f"    Browsers keep the answer for {r['MaxAgeSeconds']} seconds")
    return lines


def _origin_words(origin: str) -> str:
    reach = origin_reach(origin)
    return f"{origin} ({reach})" if reach else origin


def show_text(d: dict[str, Any]) -> str:
    """What tw-s3 cors prints when nothing is to be changed: the rules in words, and which of them are too wide."""
    rules = d["cors_rules"]
    if not rules:
        return (f"{d['bucket']} ({d['region']}): CORS is off: no website can reach the bucket from a browser. "
                "Signed requests from programs are not affected.")
    lines = [f"{d['bucket']} ({d['region']}): {len(rules)} CORS rule{'' if len(rules) == 1 else 's'}"]
    for i, r in enumerate(rules, 1):
        lines += _rule_lines(i, r)
    if d["warning"]:
        lines.append(d["warning"])
    if d["risks"]:
        lines += [f"Too wide: {risk}" for risk in d["risks"]]
        lines.append(RISKS_END)
    lines.append("Nothing was planned or changed.")
    return "\n".join(lines)


RISKS_END = "S3 still refuses a request without access of its own. tw-s3 cors replaces the rules with one safe rule."


def plan_cors(aws: Any, account: str, settings: Any, bucket: str, shape: str,
              origins: list[str] | tuple[str, ...] = ()) -> Plan:
    """The plan to set or turn off CORS on a bucket found by its name. A bad request is refused before AWS is asked."""
    _request(settings, shape, list(origins))   # refuse a bad request before reaching AWS
    region, client = locate(aws.s3, settings, bucket, account)
    return cors_plan(client, account, settings, bucket, region, shape, list(origins))


def _request(settings: Any, shape: str, origins: list[str]) -> list[str]:
    if shape not in CHOICES:
        raise PlanRefused({"shape": f"one of {', '.join(CHOICES)}"})
    origins = check_origins(origins, settings) if shape != "off" else []
    if shape != "off" and not origins:
        raise PlanRefused({"origins": "name at least one website, like https://app.example.com"})
    return origins


def cors_plan(client: Any, account: str, settings: Any, bucket: str, region: str,
              shape: str, origins: list[str]) -> Plan:
    """The plan itself, for a bucket whose region is known: the one new rule takes the place of every rule there, and the notes say
    when rules made by hand would go. Managed buckets only; no call when CORS is as asked already."""
    origins = _request(settings, shape, origins)
    tags = bucket_tags(client, bucket, account)
    if tags.get(TAG_MANAGED_BY) not in settings.marks:
        raise PlanRefused({"bucket": "CORS is set only on a managed bucket (adopt it first)"})
    old = cors_rules(client, bucket, account)
    new = [rule(origins, shape, settings.cors_max_age_seconds)] if shape != "off" else []
    notes: list[str] = []
    if shape == "off":
        notes.append("Browsers can no longer reach the bucket from other websites. Signed requests from "
                     "programs are not affected.")
    else:
        notes.append(f"{SHAPE_WORDS[shape]} from {', '.join(origins)}; browsers remember the bucket's answer "
                     f"for {settings.cors_max_age_seconds} seconds.")
        notes.append("CORS does not make anything public: every request still needs a signature the "
                     "bucket's own access rules accept.")
    if ANY in origins:
        notes.append("Any website may ask: the bucket name must be typed back to apply.")
    foreign = [r for r in old if not own_rule(r)]
    unchanged = same(new, old)
    if foreign and not unchanged:
        notes.append(f"Replaces {len(foreign)} CORS rule{'' if len(foreign) == 1 else 's'} made or changed by hand: {describe_cors(foreign)}. "
                     "The bucket name must be typed back to apply.")
    if unchanged:
        calls: tuple[Call, ...] = ()
    elif new:
        calls = (Call("PutBucketCors", {"Bucket": bucket, "ExpectedBucketOwner": account,
                                        "CORSConfiguration": {"CORSRules": new}},
                      f"Let browsers on {len(origins)} website{'' if len(origins) == 1 else 's'} {shape.replace('-', ' and ')}"),)
    else:
        calls = (Call("DeleteBucketCors", {"Bucket": bucket, "ExpectedBucketOwner": account},
                      "Remove the bucket's CORS rules"),)
    if not calls:   # already as asked: the notes above would describe a change that is not made
        notes = ["Nothing to do: CORS is already off." if shape == "off" else "Nothing to do: CORS is already as asked."]
    return Plan(bucket, region, account, {"shape": shape, "origins": origins}, calls, {"cors": new},
                tuple(notes), action="cors", before={"tags": tags, "cors": old})


def cors_needs_name(plan: Plan) -> bool:
    """Any origin, or replacing rules people made or changed by hand, needs the bucket name typed back."""
    old = (plan.before or {}).get("cors") or []
    if not plan.calls:
        return False   # nothing is replaced
    return ANY in (plan.request.get("origins") or []) or any(not own_rule(r) for r in old)
