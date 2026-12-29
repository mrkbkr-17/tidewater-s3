"""The error catalogue, docs/errors.md, holds every refusal and error tw-s3 can show, with what it means and how to
fix it.

tests/error_scan.py reads them out of the source: raises, field problems, fail(...) lines, refused and failed applies
and setups, the toolkit's errors and the words for AWS's codes. A new one without a row here fails by name, and so
does a row no source makes any more. No AWS calls.
"""
from __future__ import annotations

import dataclasses
import pathlib
import re
from typing import NamedTuple

import error_scan as SCAN
import pytest
from tidewater_s3 import cli
from tidewater_s3 import refusals as R
from tidewater_s3.settings import Settings

PAGE = pathlib.Path(__file__).resolve().parents[1] / "docs" / "errors.md"
# A line with fewer letters of its own than this fits only the very same wording ("pick …" is not every "pick ...").
OWN_LETTERS = 12

# Places whose words are made elsewhere, each read where it is made: an error caught and said again (str(e), e), a
# function's problem words (problem, why, words), problems gathered first, an AWS code's words (trouble.py).
# A new kind of place fails test_no_error_is_passed_over until it is looked at: make the words readable to the
# scan (tests/error_scan.py), or add the place here when its words are already read somewhere else.
CARRIED = {
    ('manage_many.py', 'NotFound()'),                       # the kit's own words
    ('manage_many.py', 'PlanRefused(problems)'),            # manage_list.py's and manage_tags.py's words, gathered
    ('manage_tags.py', 'PlanRefused(problems)'),            # the New bucket form's and tags.py's words, gathered
    ('manage_many.py', "PlanRefused({'mode': why})"),       # _may's two sentences, which the card shows before anybody can press Save
    ('manage_many.py', 'VIEW_ONLY.ViewOnly()'),             # view_only.WORDS, its one sentence (test_view_level.py holds it)
    ('view_only.py', 'ViewOnly()'),                         # the same
    ('manage_run.py', 'coded(code, region or reached(e), writing)'),     # said beside one bucket of a run: that file's words by AWS's code
    ('web.py', "PlanRefused({'namespaces': words})"),       # table_form.namespaces_wrong's words, read there
    ('systemtags.py', 'TagsChanged'),      # its words are trouble.py's, by its code
    ('stop_managing.py', "PlanRefused({'grants': why})"),     # access_problem's words, read there
    ('stop_managing.py', 'access_problem(had)'),
    ('change.py', "PlanRefused({'bucket': why})"),           # acl_words: the sentence says what to do
    ('web.py', "PlanRefused({'bucket': f'{title}. {because}'})"),     # choose.reason: the words of the reason's own page
    ('web.py', 'ANSWER.with_not_kept(CHOOSE.done(plan), result.message)'),     # said when it went well
    ('tables.py', "PlanRefused({'tags': why})"),            # tag_count_problem's words, read in recipe.py
    ('region_keys.py', 'LookupError(region)'),  # caught where it is raised: the key is then not compared
    ('region_keys.py', 'held'),             # _ask's own refusal, kept half a minute and raised again
    ('check.py', 'error'),                  # AWS's own error, kept for the region's other buckets and raised again (_KeyLists)
    ('web.py', 'NotFound()'),
    ('web.py', "PlanRefused({'who': self._who_empty()})"),  # _who_empty's words, read there
    ('setup.py', '_stopped_at(call)'),      # its words, read there
    ('settings.py', 'AdminOnly'),           # the toolkit's one sentence, read in its settings.py, as is the next
    ('toolkit/settings.py', 'AdminOnly'),
    ('toolkit/console.py', 'str(e)'),       # why a token file is refused: read_token's words, read in toolkit/serve.py
    ('identity.py', 'SystemExit(main())'),  # credential_process's exit code; its words are printed by main()
    ('sudo_sign_in.py', 'SystemExit(main(sys.argv[1:]))'),  # the same: the kind of error, for the AWS SDK
    ('carry_on.py', 'Busy'),  # said in full by files.py
    ('catalog_list.py', 'AnotherCheck'),  # said in full by web.py, as is the next
    ('catalog_list.py', 'NotAPart'),
    ('files.py', 'KeyboardInterrupt'),  # Ctrl-C passed on to a copy's thread
    ('cli.py', 'KeyboardInterrupt'),  # a sample service's stop signal taken as Ctrl-C: it stops, nothing is said
    ('safe_paths.py', 'OSError(errno.EINVAL, os.strerror(errno.EINVAL), str(path))'),  # the computer's own words, as for any file
    ('access_points.py', "PlanRefused({'point': f'{name}: {problem}'})"),
    ('access_points.py', 'problems'),
    ('access_points.py', 'refused'),  # AWS's own refusal, raised again
    # The shared way of making a change (_Making): its words are read at each caller, and the mapping where it is written.
    ('apply.py', 'TR.with_words(e, unread)'),
    ('apply.py', 'changed(e) if callable(changed) else TR.recheck(e, changed)'),
    ('apply.py', 'stopped(run) if callable(stopped) else _stopped(run, stopped)'),
    ('apply.py', "differs.format(settings=', '.join((d['setting'] for d in result.differences))) if result.differences else done"),
    ('apply.py', 'NO_ACCESS[plan.action]'),
    ('apply.py', 'changed'),        # _apply_network's own function, read there
    ('apply.py', 'stopped'),        # _apply_notify's own function, read there
    ('apply.py', "_stopped(run, '')"),
    ('apply.py', 'str(exc)'),
    ('apply.py', 'removes_for_good(plan) or result.message'),      # removals.py's three refusals: "…: type the bucket name back exactly …"
    ('apply.py', "result.message.replace(TR.code_words(last['error']), DENY.refusal_words(refusal), 1)"),
    ('door.py', 'self.ended()'),    # Disconnected or OffForNow: their words are trouble.py's, by their code
    ('door.py', 'OffForNow()'),     # the same
    ('door.py', 'NotConnected()'),  # the same
    ('denies.py', "refusal_words(denied, own=True) + UNDONE.get(command, ' Nothing was changed.')"),
    ('apply.py', 'denied'),  # denies.stops: the plan's own note on an explicit deny
    ('asked.py', 'PlanRefused(problems)'),
    ('asked.py', "PlanRefused({'name': f'{name!r}: {problem}'})"),
    ('asked.py', "PlanRefused({'region': problem})"),
    ('asked.py', "PlanRefused({'transitions': str(e)})"),
    ('tag_filter.py', "PlanRefused({'tag': str(TAGS.pair_problem(key, value))})"),
    ('budget.py', 'CantRead(str(problem), problem.reason, problem.keep)'),  # its own refusal, kept and given again
    ('aws.py', 'NoCredentialsError()'),
    ('aws.py', 'self._switch_failed(e)'),       # the switch's own words, or gone.py's (the codes in trouble.S3_TROUBLE)
    ('aws.py', 'self._switch_failed(e.__cause__ or e)'),
    ('aws.py', 'said'),     # gone.translate: the same
    ('trouble.py', 'NoAws(str(cause))'),    # the same
    ('web.py', 'HttpError(409, TR.why(e))'),    # Check again: why the call failed, in trouble.py's words
    ('backups.py',
     "TR.stopped(call.operation, error_code(e), '', len(result.calls) > 1) if unclear(error_code(e)) else TR.with_words(e, result.message)"),
    ('as_found.py', "PlanRefused({'bucket': why})"),     # its one sentence, REFUSED, read where problem() gives it
    ('change.py', "PlanRefused({'tags': TAGS.required_words(missing, settings)})"),     # tags.py's words
    ('change.py', 'PlanRefused(bad)'),
    ('change.py', 'PlanRefused(lost)'),
    ('change.py', 'PlanRefused(problems)'),
    ('check.py', 'CheckStopped(words, len(listed) + index, len(listed) + len(directory))'),
    ('check.py', 'CheckStopped(words, len(listed), len(listed))'),
    ('check.py', 'CheckStopped(words, len(result.buckets) + result.skipped + len(result.errors), len(listed))'),
    ('check.py', 'RuntimeError(listed)'),
    ('cli.py', '_check_now(args, settings, aws, out, err)'),  # tw-s3 check itself, read where its words are made
    ('cli.py', 'NoAws(str(e))'),
    ('cli.py', "PlanRefused({'region': region_trouble(off)})"),  # region_off.region_trouble supplies the words
    # partitions.py supplies the words for a region, an ARN or a sign-in outside the standard AWS regions
    ('account_guard.py', 'WrongAccount(apart)'),
    ('cli.py', "PlanRefused({'region': apart})"),
    ('events.py', "PlanRefused({'target': apart})"),
    ('grants.py', "PlanRefused({'principal': apart})"),
    ('settings.py', "SettingsError(f'{name}: {apart}')"),
    ('settings.py', 'repr(region) + apart.removeprefix(region)'),
    ('web.py', "PlanRefused({'region': region_trouble(off)})"),
    ('cli.py', 'reason'),  # files.lock_refusal supplies the words
    ('cli.py', 'said'),  # files.link_trouble supplies the words for a failed share link
    ('cli.py', 'PlanRefused(bad)'),
    ('toolkit/tags.py', 'bad'),      # the list's own sentences, made by check_tags
    ('toolkit/tags.py', "TagProblem({field: ' '.join(self.problems.values())})"),
    ('cli.py', "PlanRefused({'usage': TABLE_USAGE[do]})"),
    ('cli.py', 'SystemExit(EXIT_USAGE)'),
    ('cli_parser.py', 'UsageError(self, message)'),
    ('__init__.py', 'AttributeError(name)'),  # Python's own answer to a name the package does not have; no command shows it
    ('cli.py', '_nothing_done(args, e)'),  # why in plain words, what was not done, and the command (test_signin_midway.py, test_slowdown.py)
    ('cli.py', 'file_message(e)'),
    ('cli_parser.py', 'clean(message)'),
    ('cli.py', 'str(e)'),
    ('console_settings.py', 'PlanRefused(problems)'),
    ('console_settings.py',
     'PlanRefused({key: str(e).replace(key, fields[key].label.lower() if key in fields else key)})'),
    ('export.py', 'named(e, name)'),
    ('express.py', "PlanRefused({'zone': problem})"),
    ('goback.py', "PlanRefused({'file': why})"),
    ('goback.py', "PlanRefused({k: f'{name}: {words}' for k, words in e.problems.items()})"),  # the same words after the file's name
    ('plan.py', 'e if str(path) in words else PlanError(f"{path}: {plain(words, \'plan\')}")'),  # the same
    ('depth.py', 'ValueError'),  # one of the tool's own files nested too deeply: caught by its reader, which says what follows
    ('goback.py', '_already_back()'),  # read where it is made
    ('files.py', 'failed[0]'),
    ('files.py', 'FilesRefused(profile_missing(self.profile))'),  # a pasted stand-in like YOUR-PROFILE: says what it stands for
    # KMS key refusals in the files commands.
    ('files.py', 'SampleError(state)'),
    ('grants.py', 'error'),
    ('key_health.py', 'bool(_codes(error) & TR.KMS_REFUSED)'),
    # Downloads that stop part-way: internal signals caught in files.py and turned into the plain words listed there.
    ('files.py', '_DownloadChanged(count)'),
    ('files.py', '_FileChanged()'),  # an upload in parts whose file changed meanwhile: the same, in _put_parts
    ('files.py', '_DownloadCut(count, False, e)'),
    ('files.py', '_DownloadCut(count, False, e.__cause__)'),
    ('files.py', '_DownloadCut(count, True)'),
    ('files.py', '_StreamCut()'),
    ('files.py', '_StreamCut(e)'),
    ('files.py', '_WriteFailed(e)'),
    ('files.py', 'e.__cause__ if e.__cause__ is not None else e'),
    ('image.py', 'SetupFailed(plan.refused[0])'),
    ('image.py', 'SetupFailed(result.message)'),
    ('image.py', 'SystemExit(main())'),
    ('malware.py', 'ValueError'),
    ('many.py', 'TypeError'),  # caught in read_note, which says what is damaged
    ('many.py', 'error'),  # AWS's own refusal of the first batch, raised again
    ('network.py', "PlanRefused({'network_default': ''})"),
    ('recipe.py', "'; '.join(dict.fromkeys(parts))"),
    ('recipe.py', 'PlanRefused(problems)'),
    ('recipe.py', "PlanRefused({'tags': problem})"),
    ('recipe.py', 'tag_count_problem(own_tags, tags)'),
    ('recipe.py', "PlanRefused({'name': problem})"),
    ('recipe.py', "PlanRefused({'transitions': str(exc)})"),
    ('recipe.py', 'ValueError(spec)'),
    ('recipe.py', 'wrong'),
    ('refusals.py', '{k: plain(v) if isinstance(v, str) else v for k, v in problems.items()}'),
    ('replication.py', "PlanRefused({'destination' if k == 'bucket' else k: v for k, v in e.problems.items()})"),
    ('retries.py', 'copy.copy(error)'),
    ('retries.py', 'ClientError(parsed, operation.name)'),
    ('retries.py', 'caught_exception'),
    ('cli.py', 'SettingsError(damage)'),
    ('settings.py', "SettingsError(f'{console_path(state_dir)}: {e}')"),
    ('settings.py', "SettingsError(f'{name} {problem}')"),
    ('settings.py', "SettingsError(f'{name}: {problem}')"),
    ('settings.py', 'SettingsError(str(e))'),
    ('settings.py', 'SettingsError(words)'),
    ('settings.py', '_unknown(str(inner), known, key)'),
    ('settings.py', '_unknown(str(key), known)'),
    ('trouble.py', 'NoAws(clock)'),
    ('trouble.py', 'clock_words(e) or no_answer(e) or kit_sign_in_trouble(e)'),
    ('upgrade.py', '_by_hand(p, gone[0][0])'),
    ('upgrade.py', '_by_hand(p, key)'),
    ('settings.py', 'e'),
    ('settings.py', 'located'),
    ('settings.py', '_in_file(e, where)'),
    ('setup.py', 'f"{name}: {e.problems[\'grants\']}"'),  # policy_size.checked
    ('setup.py', 'TR.explain(result.message, [code])'),
    ('setup.py', 'TR.with_words(e, result.message)'),
    ('tables.py', 'PlanRefused(problems)'),
    ('tables.py', "PlanRefused({'name': f'{name!r}: {problem}'})"),
    ('tables.py', "PlanRefused({'region': problem})"),
    ('tables.py', 'taken'),
    ('tags.py', "PlanRefused({'tags': str(e)})"),
    ('tags.py', 'out'),
    ('tags.py', 'why'),
    ('toolkit/aws.py', 'CallRefused(self._service, method)'),
    ('toolkit/aws.py', 'RoleSwitchFailed(role_arn, e)'),
    ('toolkit/aws.py', 'TROUBLE.get(code)'),
    ('toolkit/aws.py', '_SIGN_IN.get(_code(e))'),
    ('toolkit/aws.py', '_SIGN_IN[kind.__name__]'),
    ('toolkit/aws.py', 'str(cur)'),
    ('toolkit/aws.py', 'str(e)'),
    ('toolkit/aws.py', 'words'),
    ('toolkit/naming.py', 'NamingError(missing)'),
    ('toolkit/naming.py', 'NamingError(problems)'),
    ('toolkit/naming.py', 'NamingError({field: words})'),
    ('toolkit/naming.py', '{n: w for n in names if (w := a.problem(n))}'),
    ('toolkit/plan.py', 'problem'),  # PlanNotSaved, which plan.py raises as a plain OSError and cli.file_message says
    ('toolkit/serve.py', 'NotFound()'),
    ('toolkit/settings.py', '_not_a_setting(key, known, old)'),
    ('toolkit/settings.py', '_not_a_setting(wrong[0], known, old, key)'),
    ('toolkit/settings.py', '_wrong_type(key, k, value)'),
    ('toolkit/settings.py', "error(f'{what} {shown_path(chosen)} {e}')"),  # settings.shared_file: TomlProblem's words
    ('toolkit/serve.py', 'message'),
    ('toolkit/serve.py', "HttpError(400, words['length'])"),  # these four: web.HTTP_WORDS has S3's sentences
    ('toolkit/serve.py', "HttpError(400, words['two-lengths'])"),
    ('toolkit/serve.py', "HttpError(411, words['chunks'])"),
    ('toolkit/serve.py', "HttpError(413, words['too-large'])"),
    ('toolkit/serve.py', 'HttpError(400, str(e))'),  # unused.py's words to the console, which no person reads
    ('transitions.py', 'ValueError(overlap_problem((other, others), (prefix, steps)))'),  # read where it is made
    # Its words are read in the table WORDS there and in web.BODY_WORDS.
    ('toolkit/strict_json.py', 'JsonRefused(NOT_JSON, say[NOT_JSON])'),
    ('toolkit/strict_json.py', 'JsonRefused(NOT_OBJECT, say[NOT_OBJECT])'),
    ('toolkit/strict_json.py', 'JsonRefused(NOT_TEXT, say[NOT_TEXT])'),
    ('toolkit/strict_json.py', 'JsonRefused(TOO_DEEP, say[TOO_DEEP])'),
    ('toolkit/strict_json.py', 'JsonRefused(TWICE, say[TWICE])'),
    ('toolkit/strict_json.py', 'Twice'),  # caught in goback.py, many.py and unread.py, which say it
    ('toolkit/tags.py', 'TagProblem(found)'),
    ('toolkit/tags.py', 'TagProblem({field: words})'),
    ('toolkit/tags.py', "TagRulesError(f'{where}: {words}')"),
    ('toolkit/tags.py', 'TagRulesError(words)'),
    ('toolkit/tags.py', '{}'),
    ('trouble.py', 'off_words(code, region) or kit_trouble_words(ALIASES.get(code, code)) or S3_TROUBLE.get(code)'),
    ('plan.py', '_unwritten(e, path)'),  # cli.file_message says it
    ('undo.py', 'UndoNoteError(why(e))'),
    ('web.py', 'HttpError(400, problem)'),  # access_points.name_problem
    ('web.py', 'HttpError(400, str(e))'),
    ('web.py', 'HttpError(422, plain_reason(problems))'),
    ('web.py', 'HttpError(503, str(e))'),
    ('web.py', 'NotFound(str(e))'),
    ('web.py', 'PlanRefused(problems)'),
    ('web.py', 'PlanRefused(tag_problems)'),
    ('web.py', "PlanRefused({'plan': str(e)})"),
    ('web.py', "PlanRefused({'who' if k == 'principal' and (not principal) else k: v for k, v in e.problems.items()})"),
    ('web.py', "PlanRefused({'who': str(e)[:1].upper() + str(e)[1:]})"),
    ('web.py', 'PlanRefused({**e.problems, **tag_problems})'),
    ('web.py', "TR.explain(text, sorted(set(codes)), region).rstrip('.')"),
    ('web.py', '_locate_refused(name, e)'),
    ('web.py', '_member_trouble(503, label, _account_words(e))'),
    ('web.py', '_read_trouble(e)'),
    ('web.py', '_read_trouble(unread)'),
    ('web.py', "_refused(body, {'plan': str(e)})"),
    ('web.py', 'trouble'),
    # A new bucket's name held back: name_free.py's deleted_taken() says why, and
    # whose() raises AWS's own answer again when it is not about the name.
    ('cli.py', "PlanRefused({'name': held})"),
    ('name_free.py', 'e'),
    ('web.py', "PlanRefused({'name': held})"),
    # MFA delete on a bucket: the words are in mfa_delete.py (checked above) and files.py's helper.
    ('apply.py', 'MFA.apply_message(mfa_problems)'),
    ('files.py', 'FilesRefused(_mfa_delete_refusal(bucket))'),
    ('mfa_delete.py', 'PlanRefused(found_problems)'),
    ('mfa_delete.py', '{}'),
}


class Row(NamedTuple):
    line: int
    says: tuple[str, ...]
    means: str
    fix: str


def rows() -> list[Row]:
    out = []
    for i, text in enumerate(PAGE.read_text(encoding="utf-8").splitlines(), 1):
        if text.startswith("| `"):
            cells = [c.strip() for c in text.strip().strip("|").split(" | ")]
            assert len(cells) == 3, f"docs/errors.md:{i} needs three cells"
            out.append(Row(i, tuple(s.replace("\\|", "|") for s in re.findall(r"`([^`]+)`", cells[0])), cells[1], cells[2]))
    return out


ROWS = rows()


def _pattern(says: str) -> re.Pattern[str]:
    if _own(says) < OWN_LETTERS:
        return re.compile(re.escape(says), re.IGNORECASE)
    return re.compile(".*".join(re.escape(part) for part in says.split("…")), re.IGNORECASE)


def _own(says: str) -> int:
    return len(re.findall(r"[A-Za-z]", says))


LINES = [(row, says, _pattern(says)) for row in ROWS for says in row.says]


def entry(words: str) -> list[tuple[Row, str]]:
    """The rows for these words: the line with the most letters of its own (two rows only when they tie)."""
    fits = [(row, says) for row, says, pattern in LINES if pattern.fullmatch(words)]
    most = max((_own(says) for _, says in fits), default=0)
    return [(row, says) for row, says in fits if _own(says) == most]


FOUND = SCAN.found()


def test_the_scan_reads_the_whole_tool():
    assert len(FOUND) > 800
    places = {f.where.split(":")[0] for f in FOUND}
    assert {"apply.py", "cli.py", "files.py", "goback.py", "image.py", "settings.py", "setup.py", "web.py",
            "toolkit/plan.py", "toolkit/serve.py", "argparse"} <= places
    assert not SCAN.stale(), "error_scan.INSIDE names words no source makes any more"


@pytest.mark.parametrize("where,words", FOUND, ids=[f.where for f in FOUND])
def test_every_refusal_and_error_is_in_the_catalogue(where, words):
    fits = entry(words)
    assert fits, f"{where}: docs/errors.md has no row for {words!r}: add one with what it means and how to fix it"
    assert len({row.line for row, _ in fits}) == 1, f"{where}: {words!r} fits {fits}"


def test_no_error_is_passed_over():
    """Every place an error is made has words the scan can read, or is known to carry words read elsewhere."""
    unread = set(SCAN.unread())
    assert not unread - CARRIED, "the scan cannot read the words of these places"
    assert not CARRIED - unread, "these places are gone; take them out of CARRIED"


def test_every_aws_code_with_words_is_in_the_catalogue():
    for code in SCAN.aws_codes():
        words = SCAN.TR.trouble_words(code)
        assert words and entry(SCAN.shape(words)), code


def test_every_row_is_used():
    used = {says for f in FOUND for _, says in entry(f.words)}
    unused = [(row.line, says) for row, says, _ in LINES if says not in used]
    assert not unused, f"no source says these any more: {unused}"


def test_every_row_says_what_it_means_and_how_to_fix_it():
    assert len(ROWS) > 200
    for row in ROWS:
        where = f"docs/errors.md:{row.line}"
        assert row.says, where
        for words in (row.means, row.fix):
            assert len(words) >= 20 and words[0] not in " |" and words.endswith("."), (where, words)
            assert not re.search(r"\b(None|Traceback|Exception|KeyError|ValueError|TypeError)\b", words), (where, words)
        assert R.has_step(row.fix), (where, row.fix)
        assert row.means != row.fix, where
    said = [says for _, says, _ in LINES]
    assert len(said) == len(set(said)), sorted(s for s in set(said) if said.count(s) > 1)


@pytest.mark.parametrize("words", [
    "pick a colour for the bucket first", "the moon is in the wrong phase (…)", "… must be purple",
    "use a ladder to reach the shelf", "one of these days", "…", "…: …"])
def test_a_new_refusal_does_not_slip_into_an_old_row(words):
    assert not entry(words), entry(words)


def _help(capsys, *command: str) -> str:
    with pytest.raises(SystemExit):
        cli.main([*command, "--help"])
    return capsys.readouterr().out


def test_every_command_and_option_it_names_exists(capsys):
    prose = {"command", "if", "together", "wrote"}     # "the tw-s3 command", "upgrade tw-s3 if ..."
    helps: dict[str, str] = {}
    for row in ROWS:
        for words in (row.means, row.fix):
            for name, rest in re.findall(r"tw-s3 ([a-z-]+)((?: (?:[A-Z]+|--[a-z-]+|on|off|only|any|list)\b)*)", words):
                if name in prose:
                    continue
                if name not in helps:
                    helps[name] = _help(capsys, name)
                for option in re.findall(r"--[a-z-]+", rest):
                    assert option in helps[name], f"docs/errors.md:{row.line}: tw-s3 {name} has no {option}"
    assert len(helps) > 15


def test_every_setting_it_names_exists():
    known = {f.name for f in dataclasses.fields(Settings)}
    for row in ROWS:
        for name in re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", f"{row.means} {row.fix}"):
            assert name in known, f"docs/errors.md:{row.line}: {name} is not a setting"


def test_the_catalogue_is_linked():
    root = PAGE.parents[1]
    assert "(docs/errors.md)" in (root / "README.md").read_text(encoding="utf-8")
    assert "(errors.md)" in (root / "docs" / "json-output.md").read_text(encoding="utf-8")
