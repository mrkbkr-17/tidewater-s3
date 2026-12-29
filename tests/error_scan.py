"""Reads every refusal and error tw-s3 can show out of the source, for the error catalogue's test.
Nothing is run and AWS is not called.

It takes over the list of tests/test_refusals_plain.py (field words, FilesRefused, SettingsError, fail(...)) and adds
what that one leaves out: every other raise, the messages of a refused or failed apply or setup, functions that return
a problem's words, the toolkit's errors and the words for AWS's error codes. A place whose words are made elsewhere
(str(e), a list of problems) is reported by unread(), so the test can ask that each is known.
"""
from __future__ import annotations

import ast
import pathlib
import re
from typing import Iterator, NamedTuple

import test_refusals_plain as RP
import tidewater_toolkit
from tidewater_s3 import trouble as TR
from tidewater_toolkit import aws as kit_aws

SRC = RP.SRC
KIT = pathlib.Path(tidewater_toolkit.__file__).parent
# Not read: the stand-ins for AWS (they answer AWS's codes, which aws_codes() covers); doctor and state, whose words
# report how things are and refuse nothing; and metric_shapes, which only tests call.
LEFT_OUT = {"sample.py", "doctor.py", "state.py", "metric_shapes.py"}
# Not read either: connect, whose words are the Connect AWS pages' own (the console shows them, as their design
# has them; no tw-s3 command does) and are held word for word by tests/test_connect.py and tests/test_connect_routes.py.
LEFT_OUT |= {f"connect/{n}.py" for n in ("__init__", "again", "checks", "errors", "leave", "page", "quick", "routes", "saved", "stays",
                                         "tpl", "value")}
# Not read while End user services is off (offered.END_USER_SERVICES): the buttons of its files page.
LEFT_OUT |= {"file_buttons.py"}
# The toolkit's modules whose errors reach a person through tw-s3. Not schedule.py: it gets only a name and a time the
# settings have checked already. The rest is for releases and tests.
KIT_FILES = ("apply.py", "aws.py", "cli.py", "console.py", "naming.py", "plan.py", "s3compat/addresses.py", "serve.py", "settings.py",
             "strict_json.py", "tags.py")
# Words of an apply or setup that went well (they share the message field with the failures).
WENT_WELL = re.compile(
    r"^(?!Read back, and)(?!.*(not as planned|one-time copy))(?:.*(read back\b.*as planned|as planned\.$|, read back\.)|"
    r"(Nothing to do|Done|Done and read back|Nothing needed changing|Storage Lens verified|Notifications verified|"
    r"Verified upload scanning settings|Directory bucket (deleted|verified)|"
    r"Deleted, and S3 confirms the bucket is gone|Dry run: nothing changed.*|Already set up: .*)\.?$)")
# Raised inside the tool and caught there, so nobody reads them: each place turns it into an answer listed on its own
# ("... changed after the plan was made"), or it guards against a mistake in the tool's own code. Field names and
# pieces of a longer wording ("do", "bucket") are here too.
INSIDE = {
    # Said only by End user services and its files page, which are off (offered.END_USER_SERVICES): nobody reads them.
    "files of another account's bucket: sign in to that account and use tw-s3 files",
    "End user services needs a console that says who the person is in AWS. Start S3 without --open, then open this page from the console.",
    "At least one of the pre-conditions you specified did not hold",
    "the console did not say who this person is in AWS; a newer console may be needed",
    "the person's AWS sign-in name is not in the form this tool takes", "the person's AWS groups are not in the form this tool takes",
    "the console did not say whether the person's AWS groups are complete", "My access needs a console that says who the person is in AWS",
    "plan changed", "Repeated directory listing page",
    "AWS gave the same page of a list twice, so the list is not whole",     # the toolkit's; S3 hands in its own or catches it
    "S3 keeps another SHA-256 for it than your file has",
    "metric is one of …", "range is one of …", "… is over … bytes",
    "cannot write … as TOML", "files never delete a version", "the scanner needs its own role",
    "the report reader reads only the Storage Lens report folder",
    "the access-log reader reads only the s3/ folder of the log bucket",
    "the inventory reader reads only one bucket's report folder",
    "the inventory reader fetches only manifests, never the lists of files",
    "Incomplete account reading", "Incomplete CloudWatch reading", "Repeated CloudWatch page", "Invalid storage reading", "… is not a JSON number", "a number too large for JSON",
    "NoSuchBucket", "no made-up bucket …", "NoSuchKey", "no such made-up file", "NoSuchUpload", "no such made-up upload", "InvalidObjectState",
    "the made-up file is archived", "InvalidArgument", "AccessDenied", "the made-up file is another account's",
    "PreconditionFailed", "the made-up file changed", "InvalidRange", "the made-up byte range cannot be read",
    "the made-up byte range is past the end of the file", "MalformedXML",
    "the made-up versioning status is not Enabled or Suspended", "InvalidBucketState",
    "An Object Lock configuration is present on this bucket, so the versioning state cannot be changed.",
    "Bucket is missing Object Lock Configuration", "the made-up legal hold is not ON or OFF",
    "the made-up MFA delete status is not Enabled or Disabled",
    "The request is missing an MFA header, or the MFA header is invalid.",
    "Mfa Authentication is not supported on a bucket with lifecycle configuration. Delete lifecycle configuration "
    "before enabling Mfa Authentication.",
    "MetadataTooLarge", "Your metadata headers exceed the maximum allowed metadata size", "InvalidRequest", "Bad Request",
    # the stand-in AWS's copy of boto3's refusal of user metadata that is not ASCII (the tool sends only what S3 handed it)
    'Non ascii characters found in S3 metadata for key "…", value: "…". S3 metadata can only contain ASCII characters.',
    "KeyTooLongError", "Your key is too long", "RequestHeaderSectionTooLarge",
    "Your request header section exceeds the maximum allowed size",
    "InvalidTag", "Tagging must be url-encoded text", "Tag value must be text",
    "The XML you provided was not well-formed or did not validate against our published schema",
    # the stand-in AWS's own size limits, in S3's codes and words (they never reach a person as they are)
    "EntityTooLarge", "Your proposed upload exceeds the maximum allowed size", "Part number must be an integer between 1 and …, inclusive",
    "InvalidPartOrder", "The list of parts was not in ascending order", "InvalidPart",
    "One or more of the specified parts could not be found", "EntityTooSmall",
    "The checksum of one or more of the specified parts did not match the part's checksum", "BadDigest",
    "The … you specified did not match the calculated checksum.",
    "The … checksum type cannot be used with the … checksum algorithm.",
    "the made-up checksum algorithm is not one S3 takes, or is not that of the checksum sent",
    "Your proposed upload is smaller than the minimum allowed object size",
    "Your proposed upload exceeds the maximum allowed object size",
    "The specified copy range is larger than the maximum allowable part size",
    "The specified copy source is larger than the maximum allowable size for a copy source: …",
    "The continuation token provided is incorrect", "group_roles:", "do", "bucket", "the bucket", "…: add --…",
    "ReadTimeoutError", "Read timeout on the made-up endpoint",      # the second made-up account's one slow answer (many_sample.py)
    "snoozed", "next-check",       # view_only.py: a question that was hidden, in the answer's status and until, which are no refusal
    "no_answer", "refused", "other_kind",       # budget.py: the reason beside the sentence, for a page and never shown
    # S3's words for a file encrypted with its uploader's key; files.py says it in its own (SSE_C)
    "The object was stored using a form of Server Side Encryption. The correct parameters must be provided to retrieve the object.",
    # KMS in the stand-in files.
    "ServerSideEncryptionConfigurationNotFoundError", "the made-up bucket sets no default encryption",
    "the made-up bucket's KMS key cannot be used", "the made-up sign-in is not authorized to perform: kms:Decrypt", "Forbidden", "Bad Request",
    "AccessDeniedException", "the made-up key is another account's",
    "a bucket of this name", "plan again", "apply again (with resume if the bucket is there)", "state_dir", "action", "create",
    "fields", ", not …", ", not a space", ", not U+… (…)", "; a folder here may use a-z, A-Z, 0-9 and _ . = -…",
    "settings fields must be text, whole numbers, true/false, lists of text or tables; not …",
    # the toolkit's: how it knows a clock error, an entry's "unknown" mark, the pieces of "a call in the plan is malformed
    # (...)", and renamed settings, which tw-s3 names none of (settings.py says those itself)
    r"\s*Signature (expired|not yet current)\b", "RequestTimeTooSkewed", "unknown",
    "each call needs an operation and its parameters", "its operation is not the name of an AWS operation",
    "a parameter's name is not text", "its purpose is not one line of plain text",
    "its service is not the name of an AWS service", "it does not name its service",
    "setting … is now called …; rename it", "setting … is no longer used (…); take it out",
    "… is now called …; rename the variable", "… is no longer used (…); unset the variable",
    "the list is longer than … pages",      # the toolkit's aws.every_page; S3 names no most but in who_read.py, which has its own error
    "the naming file",      # the start of "the naming file could not be saved (...)", which has its row
}
# argparse's own wordings for a wrong command line (Python's words, shown as they are).
USAGE = ("the following arguments are required: …", "unrecognized arguments: …", "argument …: invalid choice: … (choose from …)",
         "argument …: expected one argument", "argument …: expected at least one argument",
         "argument …: invalid int value: …", "argument …: not allowed with argument …",
         "argument …: ignored explicit argument …", "ambiguous option: … could match …",
         "one of the arguments … is required")


class Found(NamedTuple):
    where: str      # file:line
    words: str      # on one line, "…" for each value


def shape(words: str) -> str:
    """The words on one line with … for each value (and one … for values side by side)."""
    words = " ".join(words.replace(RP.STAND_IN, "…").split())
    return re.sub(r"…(?:\s?…)+", "…", words)


def _has_words(words: str | None) -> bool:
    return words is not None and re.search(r"[A-Za-z]{2}", words.replace(RP.STAND_IN, "")) is not None


def _name(fn: ast.AST) -> str:
    return fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""


_SCOPE: list[ast.AST] = []     # the function the expression is in, for the names it uses
_NAMED: dict[str, ast.AST] = {}     # the words the file keeps under a name in capitals (test_refusals_plain.named_words)


def _strings(node: ast.AST) -> Iterator[str]:
    """Every wording an expression can give: both sides of an if-else, a dict's values, a call's text arguments, and
    what the same function puts in a name it uses (note = "..."; raise X(note)), or the file keeps under one (METRICS_OFF)."""
    if isinstance(node, (ast.Name, ast.Attribute)) and ast.unparse(node) in _NAMED:
        yield from _strings(_NAMED[ast.unparse(node)])
    elif isinstance(node, ast.Name) and _SCOPE:
        scope = _SCOPE.pop()                 # one step only: a name made from another name is not followed
        try:
            for n in ast.walk(scope):
                if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == node.id for t in n.targets):
                    yield from _strings(n.value)
        finally:
            _SCOPE.append(scope)
    elif isinstance(node, ast.Lambda):
        yield from _strings(node.body)
    elif isinstance(node, ast.IfExp):
        yield from _strings(node.body)
        yield from _strings(node.orelse)
    elif isinstance(node, ast.BoolOp):
        for v in node.values:
            yield from _strings(v)
    elif isinstance(node, ast.Dict):
        for v in node.values:
            yield from _strings(v)
    elif isinstance(node, ast.DictComp):
        yield from _strings(node.value)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        for words in _strings(node.func.value):       # the arguments are the values put in it, not words of their own
            yield re.sub(r"\{\w*\}", RP.STAND_IN, words)
    elif isinstance(node, ast.Call):
        for a in [*node.args, *(k.value for k in node.keywords)]:
            yield from _strings(a)
    else:
        words = RP._words(node, _NAMED)
        if _has_words(words):
            yield str(words)


def _returns_problem(fn: ast.AST) -> bool:
    """A function whose returned text is a problem's words or an error made for the caller to raise."""
    return isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and bool(
        re.search(r"(problem|refus|trouble|damaged|unknown|taken|^stopped$|^recheck$|^file_message$|^_wrong_type$|^_not_a_setting$|^_stopped_at$|^_who_empty$|^delete_stopped$|^changed$)", fn.name)
        or fn.name in RP.PROBLEM_FUNCTIONS)


def _files() -> Iterator[tuple[str, pathlib.Path]]:
    for f in sorted(SRC.rglob("*.py")):
        rel = f.relative_to(SRC).as_posix()
        if rel not in LEFT_OUT:
            yield rel, f
    for name in KIT_FILES:
        yield "toolkit/" + name, KIT / name


def _sites() -> Iterator[tuple[str, ast.AST, ast.AST]]:
    """(file, the place, the expression its words come from) for every place an error is made."""
    for rel, f in _files():
        tree = ast.parse(f.read_text(encoding="utf-8"))
        _NAMED.clear()
        _NAMED.update(RP.named_words(tree))
        within = {id(n): fn for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                  for n in ast.walk(fn)}     # the innermost function wins: ast.walk goes from the outside in
        for n in ast.walk(tree):
            _SCOPE[:] = [within[id(n)]] if id(n) in within else []
            if isinstance(n, ast.Raise) and n.exc is not None:
                yield rel, n, n.exc
            elif isinstance(n, ast.Call) and _name(n.func) == "fail" and len(n.args) >= 5:
                yield rel, n, n.args[4]
            elif isinstance(n, ast.Call) and ast.unparse(n.func) in ("making.still_so", "making.call", "making.look"):
                for a in n.args[1:]:             # apply.py's one way of making a change: the first argument is what it does
                    yield rel, n, a
            elif isinstance(n, ast.Call) and _name(n.func) == "RepeatedPage" and not rel.startswith("toolkit/"):
                yield rel, n, n.args[0]          # handed to the toolkit's every_page, which raises it
            elif isinstance(n, ast.Call) and _name(n.func) in ("ApplyResult", "SetupResult"):
                for a in [*n.args[3:], *(k.value for k in n.keywords if k.arg == "message")]:
                    yield rel, n, a
            elif isinstance(n, ast.Call) and ast.unparse(n.func) == "super().__init__" and n.args:
                if _has_words(RP._words(_NAMED.get(ast.unparse(n.args[0]), n.args[0]))):
                    yield rel, n, n.args[0]      # an error that writes its own words
            elif isinstance(n, ast.Call) and ast.unparse(n.func) in ("plan.refused.append", "plan.block"):
                yield rel, n, n.args[0]          # what setup will not touch
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    pairs = (list(zip(t.elts, n.value.elts)) if isinstance(t, ast.Tuple)
                             and isinstance(n.value, ast.Tuple) else [(t, n.value)])
                    for target, value in pairs:
                        if isinstance(target, ast.Attribute) and target.attr == "message":
                            yield rel, n, value
                        if isinstance(target, ast.Name) and (re.fullmatch(r"[A-Z_]*(TAKEN|WRONG|NO_ACCESS|HTTP_WORDS|BODY_WORDS|TABLE_USAGE|MAYBE_MADE)[A-Z_]*",
                                                                        target.id) or (rel, target.id) == ("toolkit/strict_json.py", "WORDS")):
                            yield rel, n, value
            elif _returns_problem(n):
                for r in ast.walk(n):
                    if isinstance(r, ast.Return) and r.value is not None:
                        yield rel, r, r.value


def found() -> list[Found]:
    """Every wording, once, with the first place it is made."""
    out: dict[str, str] = {}
    for where, line, _, _, words in RP.FOUND:
        if where not in LEFT_OUT:
            out.setdefault(shape(words), f"{where}:{line}")
    for rel, n, value in _sites():
        for words in _strings(value):
            out.setdefault(shape(words), f"{rel}:{n.lineno}")
    for code in aws_codes():
        out.setdefault(shape(str(TR.trouble_words(code))), f"AWS code {code}")
    for code, words in kit_aws._SIGN_IN.items():
        out.setdefault(shape(words), f"AWS code {code}")
    for name, words in TR.NO_ANSWER.items():
        out.setdefault(shape(words), f"trouble.py NO_ANSWER {name}")
    # A code nobody gave words, a refusal of the person's own sign-in, and a plan another version made.
    for name in ("UNKNOWN", "OWN_REFUSED", "MADE_OTHERWISE"):
        out.setdefault(shape(getattr(TR, name)), f"trouble.py {name}")
    for words in USAGE:
        out.setdefault(words, "argparse")
    out.setdefault("nothing here", "toolkit/serve.py NotFound()")     # its words when none are given
    return [Found(where, words) for words, where in out.items() if words not in INSIDE and not WENT_WELL.search(words)]


def stale() -> list[str]:
    """Entries of INSIDE that no source makes any more."""
    made = {shape(w) for _, _, value in _sites() for w in _strings(value)} | {shape(w) for *_, w in RP.FOUND}
    return sorted(INSIDE - made)


def aws_codes() -> list[str]:
    """Every AWS error code the tool has words for."""
    return sorted({*TR.S3_TROUBLE, *TR.ALIASES, *kit_aws.TROUBLE})


def unread() -> list[tuple[str, str]]:
    """(file, expression) for each place whose words are not written there but carried from elsewhere."""
    out = set()
    for rel, _, value in _sites():
        if not any(True for _ in _strings(value)) and not (isinstance(value, ast.Constant) and not value.value):
            out.add((rel, " ".join(ast.unparse(value).split())))
    return sorted(out)
