# tw-s3 --json output

Every `tw-s3` command takes `--json` and then prints one JSON document on standard output (plain ASCII, nothing
on standard error), with the same exit code as without it: 0 ok, 1 refused or failed, 2 wrong usage, 3 differences found. The shapes
below are kept stable. Each has a JSON Schema file in [schemas/](../schemas/README.md) (`schemas/cli/COMMAND.json`; the
console's pages have theirs there too), which is the exact contract: the tests hold every real output to it, and keep
a snapshot of each command's shape (`tests/json_snapshots/`), so no key goes or changes type unseen.
A key marked *optional* may be left out; lists may be empty; `null` is written only where shown.

## Exit codes

Every command, with or without `--json` (`tests/test_exit_codes.py` runs all of them):

| Code | Means | With `--json` |
|---|---|---|
| 0 | done, planned, nothing to do, or a check that found nothing | the command's document |
| 1 | refused or failed; nothing more was done | an error document (below) whose `error` says why: `refused` (a refusal: a name, value or bucket the tool will not take), `settings` (the settings file is missing, unreadable or has a wrong line), `aws` (AWS refused, timed out or the sign-in is missing or run out), `plan` (a plan file that cannot be read or does not match), `file` (a file or folder that cannot be used), `console`, `serve` and `token` (install and serve), `internal` (an unexpected error, identified by type in both output modes), `stopped` (you stopped the command with Ctrl-C: no refusal and no AWS error; a download keeps what came and exits 1, another command exits 130, as in a shell) |
| 1 | a run that went part-way | the command's own document: `apply` and plans with `--apply` (`status` failed or stopped), `setup --apply` with parts it would not touch, `install --apply` that could not finish, `accounts --refresh` that could not read Organizations (the kept list) |
| 1 | `check --save` that could not write the state folder | the check's own document, with `not_kept` saying why |
| 2 | wrong usage (kind `usage`): an unknown command or option, a missing or wrong value | `{"status": "error", "error": "usage", "message": TEXT}`; without `--json`, the usage line and the error on standard error |
| 3 | differences found: `check`, or an apply whose read-back differs | the command's document (`status` differences or differs) |

`--help` and `--version` print plain text and exit 0. Standard output holds exactly one JSON document whatever the
code; standard error stays empty with `--json`.

In error documents and scheduled check output, `[redacted]` marks a hidden value. In particular,
a bucket name may contain a masked account number. Use the original name when retrying a command.
Successful share links and plans can carry sensitive values. Keep that output out of logs.

## S3 Express One Zone

For directory creation, `plan.request.kind` is `express` and `plan.request.zone`
holds the Availability Zone ID. `plan.bucket` includes the zone suffix.
`plan.expected` contains tags, one encryption rule, a policy document and
a lifecycle rule array. The first call includes the directory configuration
and tags. The delete plan carries `request.kind`, the previous tags and
`expected.exists` set to false.

The check adds `kind` and `zone` to directory entries in `buckets`. These
entries count toward `managed` and `counts` and have no `fix_plan`. A regional
listing error uses `Directory buckets` in the error's `bucket` field, with
the region and error code. A tag read failure names the affected bucket.

## Errors (every command)

`{"status": "error", "error": KIND, "message": TEXT}`, plus `"problems": {FIELD: TEXT}` when KIND is `refused`.
KIND is one of `settings`, `refused`, `plan`, `aws`, `file`, `console`, `serve`, `token`, `usage`, `internal`, `off` (S3 is turned off for now, so AWS was not asked). An AWS failure says why in plain words
and what to do, never AWS's code or its own message (which can hold role sessions, emails and other accounts). AWS's code is only
in fields of its own, for scripts: `error` in the rows of `errors`, `refused` and `calls`, `code` in the rows of `failed`, the values of
`errors` in `tables list`, and `multi_region_error`. The words stand beside it (`why`, `reason`, `reasons`, `multi_region_why`, or the result's `message`).

What each error means and how to fix it: [errors.md](errors.md).

When AWS answered the call the error came from, the document adds `"details": TEXT` and `"support": {request_id,
extended_request_id (S3 only), at}` (`at`: AWS's own time of the answer, UTC, `2026-12-21T18:25:22Z`; the time it came
when AWS gave none). TEXT is `For a support case: AWS request ID …, extended request ID …, 2026-12-21 18:25:22 UTC.`;
without `--json` it is the line under the error on standard error. The message never holds them. An apply result that did
not end well has the same two fields for the refusal it stopped on, and that call's row in `calls` has `support`; the
console service's error answers (any status but 200) carry them too. A row of `errors` or `refused` in `check`, and of `errors` in
`reads`, has the two fields for the AWS answer that kept that bucket from being read; without `--json` the line stands under the
row's own. On a bucket's page, a line whose part could not be read while the page still shows ends its `details` with TEXT; its
`value` never holds it. Nothing is added when no AWS answer named a request
ID (no network, or the tool's own refusal).

Every refusal is one plain line: what went wrong, then the step that fixes it (`src/tidewater_s3/refusals.py`). TEXT
is that line; with `problems`, each FIELD's TEXT has its own step and TEXT is them joined with "; ". Without
`--json`, standard error has one line per field, `Refused: FIELD: TEXT`, or one line `Error (KIND): TEXT`. The
console service's 422 answers carry the same words.

## Reads

| Command | Document |
|---|---|
| `export` | `{"format": "tofu" or "terraform" or "cloudformation", "modules": {BUCKET: DOCUMENT_TEXT}, "notes": [TEXT], "out": PATH (optional)}`. Each value is the complete JSON file as a string, including its final newline. |
| `settings` | every setting by name, in the settings file's order. With `--upgrade`: `{status, settings_file, "retired": [{setting, line, why}], backup}`: `status` is `nothing to do`, `planned` (a dry run) or `done`; `backup` is the copy's path, null until `--apply` made one |
| `regions` | `{"regions": [{region, default, new_buckets, kms_key, access_log_bucket, sensitivities[]}]}` (kms_key and access_log_bucket: null when the region has none) |
| `accounts` | `{"source": "settings" or "organizations", "read_at": TIME or null, "problem": TEXT or null, "organization_accounts": N or null, "accounts": [{label, id, from: "settings" or "organizations" or "both", name (when Organizations named it)}], "left_out": [{label, id, name, state, words}]}`. Never an email address. With `--refresh`, a failed read exits non-zero (the kept list is still printed with account IDs masked). |
| `tips` | `{"at": TIME or null, "total_saving": N, "tips": [{bucket, kind, saving, title, why, how}]}` |
| `sizes` | `{"at": TIME or null, "over": N, "buckets": [{bucket, size_gb, limit_gb, source, percent, state}]}` |
| `exposure` | `{value: N of 100 or null, unit, segments, tone, line, as_of, weights: {CHECK: N}, known, "unknown": [NAME], "lowers": [{key, label, points, buckets, action}], "rows": [{bucket, score, "checks": [{key, label, ok, line}], "lowers": [{key, label, line, points, action}]}]}` (action: repair or review) |
| `history` | `{metric, label, unit, range, ranges: [RANGE], metrics: [METRIC], "months": [{month, label, short, end, value, text, last_year, partial, buckets}], "stats": [{value, label}], since, line, kept}` (value: GB, dollars or objects; null for a month nothing was read in; unit null with no months) |
| `reads` | `{value: N or null, unit, line, gb, dollars, after_days, as_of, "forgotten": [NAME], "rows": [{bucket, state, days, covered, line, last_read, logged_since, gb, dollars}], "errors": [{bucket, region, error, why, details?, support?}]}` (counts and dates only; `details` and `support` as under Errors, when AWS answered the read it refused) |
| `owners` | a list (not an object): `[{value, label, kind, buckets, you}]` |
| `doctor` | `{"kind": "tidewater-s3/doctor", "status": "ready" or "missing", "missing": [ID], "not_set_up": [ID], "parts": [{id, what, state, words, "steps": [TEXT]}]}` (state: ok, missing, not set up or not checked; exit 1 while `missing` is not empty). Settings that cannot be read are a part here, not an error document. |
| `schedule` | `{kind, at, "files": {NAME: TEXT}, "written": [], "install": []}` |
| `install` | `{status, console_url, plug_in_file: PATH or null, message, "steps": [{what, state, detail}], "service_unit": {NAME: TEXT}, "check_timer": {NAME: TEXT}, check_install[], written[], service_install[], "tag_rules": {file, started, would_start}}` (status: planned, done, unchanged, needs-console or failed; a step's state: ok, would, done, needs or failed; `service_unit` and `check_timer` hold the unit files' text, `service_install` and `check_install` the commands that install them, `written` the files `--dir` wrote; `tag_rules`: the shared tag rules file, and whether this run started it or would) |
| `uninstall` | `{kind, status: "listed", removes_nothing: true, stays?, half_made[]?, may_be_missing?, about?, stays_here[]?, account_id, regions[], "parts": [{id, where, what, names[], made_by, steps[], note, holds_data, found, paths[]}], not_listed}` (found: true or false for files on this machine, null for parts in AWS, which are not looked up; holds_data: removing it loses data; not_listed: what is left out, in words; stays, half_made: only with `--stays-in-aws`, half_made is what a setup that stopped partway had made, may_be_missing says, in words, that this user may not read the service's notes, so parts may be missing; stays_here: only with the apt package, what stays on this computer, in words) |
| `serve` | `{status: "serving", url, version, open, sample, plugin_id}` |
| `setup` | `{status, "plan": {account_id, already[], refused[], calls[], "settings": {NAME: VALUE}}}`; when the live role was read, plan adds `"role_check": {exists, adds[], drops[], others[], unsure}` (others and unsure optional; `unsure` is true when setup cannot tell whether the setup file made the role); `then[]` when steps remain; with `--apply`, `"result": {status, message, "calls": [{operation, region, ok, error (optional)}]}`, its `status` `refused` with no calls when something is in the way |
| `check` | `{status, clean, managed, "counts": {STATUS: N}, unmanaged_skipped, "unmanaged": [{bucket, region, created, reason, managed_by?}], "buckets": [ENTRY], "errors": [{bucket, region, error, why, details?, support?}]}`, plus `"refused": [{bucket, region, error, why, details?, support?}]` when AWS refused this role some buckets' tags (`details` and `support` as under Errors, when AWS answered the call the row is for), `unmanaged`: the buckets this tool does not manage (reason: `none`, `other-tool`, `refused`, `region-off` or `old-access`; created: a day, or null); plus `"plan_files": {BUCKET: PATH}` with `--fix-plan`, plus `not_kept` (why, in words; exit code 1) when `--save` could not write the state folder |
| `who` | `{bucket, region, managed, public, public_off[], account_off[], policy_bytes, object_ownership, analyzers[], notes[], "entries": [{source, who, access, level, where, effect, condition, public, principal, sid, note, via, finding}]}` (public: `blocked` or `not fully blocked`, from the bucket's Block Public Access and the account's own together; public_off: the bucket's own switches that are off; account_off: the account's, only when it could be read; policy_bytes: the bucket policy's size without spaces, 0 when there is none; S3 allows 20480; object_ownership: S3's own word for it, null when the bucket never had one; ACLs are off with BucketOwnerEnforced; source `acl`: a grant in the bucket's ACL; effect: Allow or Deny; condition: empty when there is none; public: true when anyone at all can; optional: `principal` and `level` for a grant made by the tool (level: Read, Write, Read/write, Admin or Replicate, and for one from before today's levels what it lacks, like "Read/write, can't delete"), the policy statement's `sid`, `note`, and for an Access Analyzer finding its ID in `finding` and what lets it through in `via`); and `identities`: see "Who can open a bucket" below |
| `copy-jobs` | `{bucket, "copying": {on, rules, "causes": [{says, fix}], "key_by_alias": [{says, fix}], "numbers": [{label, value, details}], not_seen[]}, unread, notes[], "jobs": [{job_id, status, state, bucket, destination, made, ended, file_count, copied_count, failed_count, left_count, why, report, words}]}` (copying: the bucket's replication; on: whether a rule is switched on, and rules: the rules in words or `off`, both null when they could not be read; causes: what keeps S3 from copying, with what to do; key_by_alias: a rule that names the copies' key by its alias, whose copies work until the alias is deleted, with how to set replication again; numbers: failed and waiting copies, empty without S3 replication metrics; not_seen: what could not be looked at or is not counted; jobs newest first; unread: why the jobs could not be read, else null; status: S3's own word; state: running, waiting (for a yes), stopped, finished or unknown; made and ended: UTC, empty when S3 gives none; the counts are 0 until S3 has listed the files; why: what S3 says of a stop or a wait, else empty; report: whether S3 was asked for one; optional `report_at`: where that report should be, not checked) |
| `access` | `{bucket, region, console_url, sample, "link": {key, label, url, details}, "copies": [{key, label, value, details}], "notes": [{key, label, value, details}]}` |
| `access-point NAME list` | `{bucket, region, "access_points": [{name, network, vpc, managed, status, problems[], folder, mode, "grants": [{principal, mode, who}], "allows": [TEXT], anyone, bucket_network}], "multi_region": [{name, status, public_blocked, "regions": [{bucket, region}]}], multi_region_note}`, optional `multi_region_error` (AWS's code) with `multi_region_why` (the reason in words) (network: S3's word, VPC or Internet; status: ok, changed, by hand or not read; allows: the point's policy, one line for each statement; anyone: does that policy let anyone in: no, blocked by Block Public Access, in the VPC, or yes; bucket_network: what the bucket's own network rule adds, empty without one) |
| `scan NAME on/off` | Standard plan with action `scan`, request `{choice, folder}`, expected tags and policy, before.scan (plan settings or null). Check entries may include `scan: {scans, threats}` with unavailable counts omitted, and `scan_blocks: true` while files marked as a threat are blocked. |
| `cors NAME` (no choice) | `{bucket, region, "cors_rules": [RULE], words, warning, "risks": [TEXT]}` (cors_rules: every CORS rule as S3 holds it, with S3's own keys `ID`, `AllowedOrigins`, `AllowedMethods`, `AllowedHeaders`, `ExposeHeaders` and `MaxAgeSeconds`, `[]` when CORS is off; words: the bucket page's line for them, `off` without rules; warning: the line about wildcards, empty without one; risks: what is too wide or not a method or header S3 takes, as `check` has under `cors`) |
| `network NAME` (no choice) | `{bucket, region, "rule": {kind, ids[]} or null or {changed_by_hand}, in_policy, words}` |
| `tables list` | `{"buckets": [{name, region, arn, created, managed, owner, environment, sensitivity}], "analytics": {REGION: WORDS}, "errors": {REGION: CODE}}`, plus `"reasons": {REGION: TEXT}` when a region could not be read (WORDS: off, on (made by this tool), on (made outside this tool), not read; a bucket whose tags could not be read adds `unread`, the reason as text: who made it is then not known, so its `managed` is false and its owner, environment and sensitivity are empty) |
| `tables show NAME` | `{name, region, arn, created, managed, status, owner, environment, sensitivity, "encryption": {algorithm, key}, "key_trouble": {trouble, says, fix} (only when there is something to say about the bucket's own KMS key: off, being deleted, gone, another account's, or not looked at; `trouble` is empty when it is no problem), storage_class, "file_removal": {status, unreferenced_days, noncurrent_days} or null, namespaces[], tables, tables_more, "tables_by_namespace": {NS: N}, analytics, "differences": [{setting, expected, found}], "tags": {}}` (status: ok, differs or by hand; table names are counted, never read) |
| `storage` (no change asked) | `{bucket, region, status, "facts": [{label, value}]}` |

A check ENTRY is `{bucket, region, status, message, "differences": [{setting, expected, found}], "tags": {}}`;
optional: `owner`, `environment`, `description` (from its tags, when set), `grants` (when it has any),
`emptying` (when S3 is emptying it), `as_found` (only for a bucket managed with only its tags: how many settings are as they were found), `retention_days` and `transitions` (when its recipe could be read),
`old_version_days`, `upload_days` and `size_limit_gb` (when the bucket has its own), `kind` and `zone` (S3 Express buckets),
`exposure` (`{public_off: [SWITCH], public_policy, other_accounts, other_by_grant, tls_only, encryption, kms_expected}`, counts only, when it could be read; `public_acl` and `acl_accounts` only when the bucket's ACL lets anyone, or that many other accounts, in; `open_points` only when that many of its access points are open to anyone; `account_off`, the account's own Block Public Access switches that are off, only for a bucket with a switch of its own off and when it could be read),
`scan` (counts for the day at check time, with unavailable fields omitted),
`fix_plan` or `fix_plan_error` (with `--fix-plan`, for a bucket that differs), `access_points` (`"not read. "` and why
when the bucket's access points could not be read; points made or changed by hand are differences named
`Access point NAME`; a bucket whose replication cannot work has one difference named `Replication`, with the causes in `message`; one whose replication rule names the copies' key by its alias has one named `Replication key`, with how to set replication again in `message`; one whose inventory report is missing, late or unreadable has one named `Inventory reports`, found `missing`, `late` or `unreadable`, with what to do in `message`), `cors` (`[TEXT]`: what is too wide, or not a method or header S3 takes, in the bucket's CORS rules, or why they could not be read; no difference), `policy_size` (text, only from 16 KB on: how full the bucket's policy is of the 20 KB S3 allows, and what to merge; no difference).

With nothing there (no buckets, no kept numbers) the same keys answer with empty lists and tables: `check` is
`{"status": "clean", "clean": true, "managed": 0, "counts": {}, "unmanaged_skipped": 0, "unmanaged": [], "buckets": [], "errors": []}`;
`tips` and `sizes` have `"at": null`; `owners` is `[]` when the settings name no one and no check has run.
`check --region` takes AWS region names only (`us-east-1`); a mistyped one is refused, not an empty clean check.

## Plans

`new`, `change`, `adopt`, `delete`, `empty`, `lock`, `limit`, `backup`, `grant`, `revoke`, `notify`, `cors`,
`replicate`, `tiering`, `inventory`, `access-point` (add, remove), `network` (only, any), `tables` (new,
namespace, maintenance, analytics, delete), `undo` and `storage` with a change answer
`{"status": "planned" or "nothing to do", "plan": PLAN, "plan_file": PATH or null}`. PLAN is the plan file's content:
`{kind, version, created_by, bucket, region, account_id, "calls": [{service, operation, purpose, parameters}],
notes[], checksum}`, optional `action`, `request`, `expected`, `before`. With `--apply`, status is the
apply's (`done`, `differs`, `refused` or `failed`) and `"result"` is added. `apply FILE` answers `{status, result}`.
In `result.calls`, `CreateJob` (`replicate --existing`) has the `job_id` S3 gave. A `PutBucketTagging` call to an existing
bucket lists the tags the plan sets; apply also sends back the ones AWS keeps there itself (`aws:`), if any.

`result` is `{bucket, region, status, message, "calls": [{operation, ok, error (optional), skipped (optional), job_id (optional)}],
"differences": [{setting, expected, found}], plan_checksum}`; optional: `not_made` (the planned calls never made, after
a failure) and `undo_file` (the path `tw-s3 undo` takes). `skipped` is true for a call that was already made before.

A `tables` plan (action `tables`) names the table bucket in `bucket` (`s3tablescatalog` for analytics); its `request`
is `{do, name, region, ...}` (new adds `owner, environment, sensitivity, storage, "removal": {...}, namespaces[],
analytics`), its `expected` `{"bucket": {encryption, storage_class, removal, namespaces[], tags, tables} or null}` and/or
`{"catalog": "on" or "off"}`. Calls carry `service` `s3tables`, `glue` or `kms` (the key policy, new KMS table
buckets only).

## Files (own sign-in)

| Command | Document |
|---|---|
| `files` | `{bucket, region, prefix, up, versions, next, count, example, searched, agreed_to_pay, requester_pays, acls_on, only_deleted, "folders": [{name, key, kind}], "files": [{name, key, kind, size, storage_class, "archive": null or {state, until}, modified}], "folder_marker": null or a file as in `files`}` (only_deleted: when a listing without `--versions` shows no file and no folder, whether S3 still keeps old versions or delete markers of files deleted from there; null when something is listed, with `--versions`, in a search, on a later page or when it could not be read; acls_on: whether ACLs are on for the bucket, null when not read; when true each file and version adds `other_owner` (it belongs to another account; null when not known or for a delete marker) and the page `mixed_owners` (more than one owner, the bucket's own not known); folder_marker: the file that has the folder's own name, such as the empty one the S3 console makes to show a folder, not in `files` or count; null when there is none, on later pages and in a search; archive: null for a file that reads at once; state: archived, restoring or restored; until: when a restored copy goes, else null; S3's listings do not tell it for Intelligent-Tiering's archive tiers); with `--versions` each file adds `deleted, version_count, "versions": [{version_id, latest, deleted, size, storage_class, archive, modified}]` (size, storage_class and archive null for a delete marker); with `--object-lock` each file or version adds `object_lock` with `mode, retain_until, legal_hold` (UTC time, null for missing fields, whole value null for markers or unreadable files). With `--encryption` each file, or each version with `--versions`, adds `"encrypted_with": {kind, kms_key, bucket_key}` (kind: s3, kms, kms-dual-layer, customer-key, none, other or not-read; kms_key and bucket_key null when they do not apply; null for a delete marker; a file or version encrypted with its uploader's key (customer-key) has it with `--metadata`, `--checksums`, `--object-lock` or `--replication` too, as that is why their values are missing); with `--replication` each file, or each version with `--versions`, adds `replication` (completed, pending, failed, copy: it is itself a copy, none: no rule covered it when it was written, other or not-read; null for a delete marker), and a pending one `replication_late` (true when it was written more than 24 hours ago); with `--metadata` each file, or each version with `--versions`, adds `metadata`: `{content_type, content_encoding, cache_control, user_metadata}` (the content type, encoding and cache control are null when S3 keeps none; `user_metadata` holds S3's lower-case keys and their values; whole value null for a delete marker or when it could not be read); with `--checksums` each file, or each version with `--versions`, adds `s3_checksum`: `{algorithm, value, of}` (algorithm: S3's name, such as SHA256, CRC32 or CRC64NVME; value: as S3 writes it, in base64; of: whole, or parts when it is worked out from the checksums of the parts the file was sent in; all three null when S3 keeps none; whole value null for a delete marker or when it could not be read); with `--tag` each file, or each version with `--versions`, adds `tags` (`{KEY: VALUE}`, `{}` when it has none, null for a delete marker or when they could not be read), and the page `"tag_filter": {asked[], looked_at, matched, no_tags, not_read[], gone, folders_left_out, near[]}` (counts of this page's files; not_read: files whose tags your sign-in may not read, which may match too; gone: files deleted while this ran; near: tags that differ from the ones asked for only in capitals, spaces or value, when nothing matched), and `folders` is empty and `folder_marker` null; with `--acl` each file, or each version with `--versions`, adds `"acl": {"grants": [{who, can[], public}], public}` (its own ACL's grants to others than its owner; public: one lets in anyone, or anyone with an AWS account; an account is named by the start of its canonical ID only; null for a delete marker, when it could not be read, and where ACLs are off), and the page `"acl_view": {read, looked_at, shared, open_to_anyone[], blocked, not_read[], gone, folders_left_out}` (read: false where ACLs are off, so none was asked for; shared: files with any such grant; open_to_anyone: files with an ACL that lets anyone in; blocked: whether the bucket's Block Public Access ignores public ACLs, null when no such file is found, when it could not be read and for another account's bucket; not_read: files whose ACL your sign-in may not read, which may be open too; gone: files deleted while this ran); `deleted`, `size`, `storage_class` and `modified` are the file's current state, and `version_count` counts the versions and delete markers on this page; up is null at the top, next null on the last page; agreed_to_pay: true with `--agree-to-pay` on another account's bucket; requester_pays: is the bucket Requester Pays, null when it could not be read; with agreed_to_pay, did S3 say it charged your account |
| `get` | `{bucket, key, version_id, file, bytes, sha256, checked, "s3_checksum": null or {algorithm, value, of}, example}` and optional `notes` (s3_checksum: the one S3 keeps, as with `files --checksums`, null when S3 gave none; checked: sha256, the SHA-256 S3 keeps is the file's; checksum, another one of the whole file is, such as CRC32; parts, the one it keeps for the parts is; length, only the length was compared, as S3 gave no checksum that can be compared; notes: a download carried on from bytes received earlier, or a file that changed since a partial download so it started again); with `--agree-to-pay` on another account's bucket also `agreed_to_pay` (true) and `requester_pays` (did S3 say it charged your account) |
| `put` | `{bucket, key, bytes, parts, resumed_parts, sha256, checked, version_id, example}` (resumed_parts: how many of the parts S3 had already, with `--resume`; else 0; checked: sha256, the SHA-256 S3 keeps is the file's; parts, the one it keeps for the parts is; arrival, S3 checked it on arrival and did not say which it keeps). An upload whose SHA-256 in S3 differs is an error (exit code 1), never this document |
| `uploads` | `{bucket, region, prefix, count, more, bytes, monthly_cost, "uploads": [{key, upload_id, started_at, days, parts, bytes, storage_class, monthly_cost, clears_at, overdue}], rules_now[], example}` (the biggest cost first; monthly_cost: dollars at list prices; rules_now: the rules that clear unfinished uploads, in words, null when the sign-in may not read them; clears_at: when a rule lets S3 clear it, null when none does or it is not known; overdue: that time has passed; parts, bytes and monthly_cost null when the sign-in may not read an upload's parts; more: there are others past `--limit`, not in the totals; days: below 0 when the start is a day or more ahead, null without a date) |
| `versions` | `{bucket, region, key, "entries": [{version_id, latest, deleted, size, storage_class, archive, modified, days}], count, looked_at, next, first_page, asked_time, state_then, pick, restore_command, example}` (one file, newest first; deleted: a delete marker, with size, storage_class and archive null; next: the mark `--after` takes, null on the last page; looked_at: how many versions and markers were read; pick: the newest older version with content, on the first page, or with `--at` the version that was the file at asked_time; restore_command: brings pick back, null when that is the file as it is now; state_then: with `--at`, there, deleted or not yet; modified: "" when S3 gives no date; days: below 0 when the date is a day or more ahead, null without a date) |
| `old-versions` | `{bucket, region, prefix, file, delete_marker_count, count, bytes, monthly_cost, file_count, "by_age": [{from_days, to_days, count, bytes, monthly_cost}], "old_versions": [{key, version_id, replaced_at, days, bytes, storage_class, monthly_cost}], more, cut, rules_now[], versioning, "trim": {days, trims_more, lifecycle_rule, next_run, in_30_days, early_delete_cost, in_30_days_now, command}, example}` (file: the one named with `--file`, else null; delete_marker_count: not in count; oldest first; dollars at list prices; next_run, in_30_days and in_30_days_now: `{count, bytes, monthly_cost}` of what a rule removes; lifecycle_rule: as S3 takes it, not saved; rules_now and in_30_days_now null when the sign-in may not read the rules; more: others past `--limit`, counted but not named; cut: not every version was listed; versioning: Enabled, Suspended (paused: uploads and deletes replace a file's version without an ID for good and add no old version), off, or null when the sign-in may not read it; replaced_at: "" and days null when S3 gives no date for it; days: below 0 when it is a day or more ahead) |

| `link` | `{bucket, key, url, hours, ends, works_until, notes[], example}` |
| `rm` | `{bucket, key, status: "deleted", delete_marker, example}` and optional `notes` about Object Lock (delete_marker: the marker's ID; with `--for-good` null where versioning is off and "null" where it is paused: a version without an ID is gone for good). With `--folder`: `{bucket, folder, status, file_count, folder_marker_count, bytes, deleted_count, "failed": [{key, code, reason}], "unclear": [{key, code, reason}], not_sent, stopped, carry_on, undo_note, example}` (folder_marker_count: how many of the files are empty ones that only make a folder show; status: deleted, partly or not-deleted, and the exit code is 1 for the last two; failed: files S3 refused; unclear: files that may or may not be deleted; not_sent: how many it stopped before; stopped: why it stopped early, else null; carry_on: the command that goes on with the rest, null when all is deleted; undo_note: the note's path, null when nothing was deleted and in sample mode) |
| `class` | `{bucket, key, region, status: "planned" or "changed", from_class, to_class, from_version, version_id, bytes, parts, minimum_days, early_delete_cost, notes[], undo, example}` (planned without `--apply`: nothing was changed; parts: the requests the copy inside S3 takes, 1 (one copy) up to S3's 5 GB, else how many parts, and a note says so; early_delete_cost: the most the new class's early-delete fee can be, in dollars, null without a price; version_id: the new version's, null before the change or without versioning) |
| `restore` | `{bucket, key, from_version, status: "restored", version_id, bytes, parts, replaced_without_id, notes[], example}` (parts: 1 for one copy up to 5 GB, else how many parts it was copied in; replaced_without_id: while versioning is paused, true when the copy took the place of the file's version without an ID that held bytes, false when it replaced none, null when versioning is on or it could not be told; such a restore is refused without `--for-good`). With `--deleted`: `{bucket, folder, undo_note, status, file_count, restored_count, there_count, "failed": [{key, reason}], not_sent, stopped, carry_on, example}` (status: restored, partly or not-restored, and the exit code is 1 for the last two; there_count: files left as they are because one is there now; carry_on: the command that goes on with the rest, null when all are back) |

A share link's `url` is the one output that carries a signature of the signer's own sign-in (as any presigned
link does): it is what was asked for, shown once and never kept by the tool.

## Names with more than one kind of value

A key name has the same kind of value in every command, except these. They stay as they were first sent, since scripts
read them; a test refuses a new one. (A plan's `request`, `expected` and `before` and the settings' own names are not
counted.)

| Key | Kinds |
|---|---|
| `access_points` | a list of objects in `access-point`; text in a `check` entry (why they could not be read) |
| `buckets` | a list of objects in `check`, `sizes` and `tables list`; a list of names in `exposure` (`lowers`); a count in `history` and `owners` |
| `encryption` | an object in `tables show`; text or null in a `check` entry's `exposure` |
| `errors` | a list of objects in `check` and `reads`; by region in `tables list` |
| `files` | a list of objects in `files`; by file name in `schedule` |
| `grants` | a list of objects in `access-point`; a list of text in a `check` entry |
| `managed` | true or false for one bucket or access point; a count in `check` |
| `notes` | a list of objects in `access`; a list of text everywhere else |
| `parts` | a list of objects in `doctor` and `uninstall`; a count in `put`, `uploads`, `class` and `restore` |
| `problems` | by field in an error; a list of text in `access-point` |
| `public` | text in `who`; true or false in its `entries` |
| `refused` | a list of objects in `check`; a list of text in `setup`'s plan |
| `regions` | a list of objects in `regions` and `access-point` (`multi_region`); a list of names in `uninstall` |
| `steps` | a list of objects in `install`; a list of text in `doctor` and `uninstall` |
| `value` | a number or null in `exposure`, `reads` and `history`'s months; text everywhere else |
| `version` | a whole number in a plan (the plan format); text in `serve` (the tool's version) |
| `versions` | true or false in `files` (were they asked for); a list of objects in each of its files |

## Who can open a bucket

`identities` in `who` is everyone who can open the bucket, or might, from the account's permissions as last read:
`{version, state, read_at, failed_at, seconds, days_old, complete, looked, cannot_open, second_check, "key_rules": null or
{other_account, rules_known}, "access_points": [{name, public}], "totals": {can_open, can_read, can_write, admin, not_sure},
"rows": [ROW]}`.

- `version`: 1; it goes up when a key goes or changes its meaning.
- `state`: `ready`; `needs_permission` (the tool's role may not read the account's permissions, so `rows` holds only access
  given with the tool and somebody may be missing); `failed` (the read did not finish and there is no earlier one; the same rows).
- `read_at`: when the account was read (UTC); `failed_at`: when a later read stopped half-way, else null; `seconds`: how long
  the read took; `days_old`: null until the copy is older than the setting `stale_check_hours`.
- `complete`: false when an entry of AWS's list could not be read; `looked`: users and roles looked at; `cannot_open`: how many
  of them can't open the bucket, null when that is not known.
- `second_check`: AWS's own answer (iam:SimulatePrincipalPolicy) was asked for everyone (`done`), for some (`partly`), the role may
  not ask (`not_allowed`), or there was no list to check (`not_made`).
- `key_rules`: for a bucket with a KMS key of its own; `rules_known`: whether the key's rules could be read.
- ROW: `{name, kind, status, level, limited, level_if, limited_if, reason, policy, why_unsure, only_folder, needs_network, key_stops,
  "answers": {to_read, to_list, to_add, to_delete, to_change_settings}}` and optional `arn`, `source`, `sign_in`, `role`,
  `used_by` (`[{kind, name}]`) and `people_count`. kind: user, person (from Identity Center), role, group or account. status: can or
  not_sure. level: read, write, read-write, admin, or null; limited: `cant_delete`, `cant_add` or empty; `level_if` and
  `limited_if`: the same if what is not sure applies. reason: added_here, own_permissions or both; policy: the permission that
  does it. why_unsure: label, other_key, pattern, second_step, organization or other_account. key_stops: the bucket allows it and
  its encryption key does not. Each answer is yes, no or unsure; a grant whose list was not worked out has none.

## Secrets and account numbers

No output holds an access key, secret key, session token or the console token, from the environment, `~/.aws` or
the token file. Account numbers are not masked where the document needs them: a plan holds the signed-in account
(`apply` refuses a plan for another account), and reads show the accounts the settings name and the bucket holds.
No other account number appears; an `--offline` plan holds `<account-id>` in its place.
