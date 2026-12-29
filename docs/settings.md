# Settings reference

Upgrading? A settings file from an earlier version still loads. Settings this version no longer has
(such as `console_section`) are left out, and each command says so in one line.
`tw-s3 settings --upgrade` shows those lines; with `--apply` they become comments, after a copy of the file is
made beside it (`NAME.backup-DATE-TIME`). Nothing else in the file changes, and no command rewrites it by itself.
S3 has its own menu entry now: set `menu_label` if you want to rename it.
Keep the same state folder so earlier checks, history and console settings stay available.

Every key of the settings file, with its default and an example. All are optional: a file holds only
the keys it changes. `tests/test_settings_reference.py` checks this page against the code (every key
listed once, its default, the Settings > S3 mark, and that each example is a valid setting).

Where values come from, last one wins: the defaults below, then the settings file (`--settings FILE`,
or the file `TW_S3_SETTINGS` names), then the values saved in the console (`console-settings.toml` in
`state_dir`, only keys marked "Settings > S3: yes"), then `TW_S3_` variables (the key in capitals, like
`TW_S3_STATS_REFRESH_HOURS=6`; a list is comma-separated, a table is JSON).

The file is TOML in UTF-8 (a byte-order mark and Windows line ends are fine, for a file that was written on Windows;
tw-s3 itself is not supported on Windows yet). A file saved as UTF-16 or another encoding is refused by name, as is a key that is not a setting (with the nearest setting's name, so
`Menu_Label` or `menu-label` says "did you mean menu_label?"). Keys may also be grouped in tables of any name
(`[names]`, `[serve]`); a key in a group is checked the same way.

A value that cannot be used (the wrong type, empty where something is needed, a key that is not a setting, a region or
bucket name AWS would refuse) gives one line naming the file, the line and the setting, for example:

```text
settings.toml, line 3: regions: 'US-WEST-2' is not the name of a standard AWS region, like us-east-1; did you mean us-west-2?
```

Once a file has worked, a damaged one no longer stops the tool. Each time the settings load, a copy of the settings file and of
`console-settings.toml` is kept (`last-good-settings` in the default state folder, or in the one `TW_S3_STATE_DIR` names; with the apt
package, in the service's or your own notes folder). When a file is later empty, half written, has a value of the wrong type or a key that is not a setting,
the command and `tw-s3 serve` start with its copy and say so in one line, with the file, the key and where the copy is:

```text
settings.toml, line 2: unknown setting 'regoins'; did you mean regions? Until that is put right, tw-s3 goes on with the last good copy: …/settings.toml
```

Your file is never written over: correct it, or copy the good one back. The console shows the same under Settings > S3 until the service is
restarted. A file that never worked, one that is gone or may not be read, and a wrong `TW_S3_` variable still stop the command.
`tw-s3 setup`, `uninstall` and `settings --upgrade` go by the file itself, so they stop too; `tw-s3 doctor` names what is wrong.

A value saved in the console names that file's line; one from a variable names the variable (`TW_S3_REGIONS`).
A very long value is cut in the error, with its length. Paths (`state_dir`, `token_file`, `tag_rules_file`,
`naming_file`) must be ones this machine can have: `~name` needs a person of that name here.
Bucket names (`access_log_buckets`, `scan_buckets`) follow S3's naming rules; the keys of `size_limits` may also be
older names (capitals, underscores), which some buckets still have.

A twelve-digit account number in an example is AWS's documentation example, never a real one.

## Names, regions and choices

### `name_pattern`

Default: `"{scope}-{environment}-{region_short}-{code}"` · Settings > S3: yes

The suggested name for a new bucket. Fields: `{scope}` (the project, or the owner for a personal bucket), `{environment}`, `{region_short}` (like `use1`), `{region}`, `{code}` (4 random letters and digits), `{account}`, `{project}`, `{owner}`, `{purpose}`. It needs one of `{scope}`, `{project}` or `{owner}`, and `{code}` or `{account}`, and may not start or end with a hyphen or hold two in a row (no name made from it could be used). The shared naming file wins when it has an `[s3]` pattern (see Bucket names in the README). Existing buckets keep their names.

Example: `name_pattern = "{scope}-{environment}-{code}"`

### `regions`

Default: `["us-east-1"]` · Settings > S3: yes

Regions new buckets may be made in; the first is the default. `"*"` after it allows any commercial region (a bucket that needs KMS still needs a key for its region).

Example: `regions = ["us-east-1", "eu-west-1", "*"]`

### `reserved_names`

Default: `[]` · Settings > S3: yes

Bucket names New bucket refuses, whatever the pattern suggests.

Example: `reserved_names = ["backups", "logs"]`

### `naming_file`

Default: `""` · Settings > S3: no

The shared naming file every Tidewater tool reads. Empty: `TIDEWATER_NAMING_FILE`, else `~/.config/tidewater/naming/naming.toml`.

Example: `naming_file = "~/naming.toml"`

### `environments`

Default: `["dev", "qa", "prod"]` · Settings > S3: no

The environments offered on New bucket (lowercase, digits, single hyphens; not empty). Used only on a computer with no list of tags: in the console they are in Settings, Tags.

Example: `environments = ["dev", "test", "prod"]`

### `sensitivities`

Default: `["public", "internal", "confidential", "restricted"]` · Settings > S3: no

The sensitivities offered, least sensitive first. A change may move a bucket up the list, never down.

Example: `sensitivities = ["public", "internal", "confidential", "restricted", "secret"]`

### `kms_sensitivities`

Default: `["confidential", "restricted"]` · Settings > S3: no

Sensitivities that must use a KMS key of your own in the bucket's region (from `kms_keys`). Must be a subset of `sensitivities`.

Example: `kms_sensitivities = ["restricted"]`

### `kms_everywhere`

Default: `false` · Settings > S3: yes

`true`: every sensitivity needs a regional KMS key, not only `kms_sensitivities`. Set `kms_keys` first; keys and their requests cost money.

Example: `kms_everywhere = true`

### `kms_keys`

Default: `{}` · Settings > S3: no

Region to KMS key or alias ARN, one per region (a key works only in its own region). `tw-s3 setup --kms` prints the lines to add.

Example: `kms_keys = { us-east-1 = "arn:aws:kms:us-east-1:111122223333:alias/tidewater-buckets" }`

### `access_log_buckets`

Default: `{}` · Settings > S3: no

Region to the bucket that receives that region's S3 access logs (S3 logs only to a bucket in the same region). New buckets in a listed region get access logging; inventory reports and the free Storage Lens report are written there too. `tw-s3 setup --log-buckets` makes them and prints the lines to add. A region with none is named on Settings > S3.

Example: `access_log_buckets = { us-east-1 = "s3-access-logs-111122223333-us-east-1" }`

### `account_regional_names`

Default: `false` · Settings > S3: yes

`true`: new buckets and new log buckets are made in the AWS account regional namespace (names end in `-{account}-{region}-an`, counted in the 63 characters). Existing buckets keep their names.

Example: `account_regional_names = true`

## New bucket form and retention

### `default_environment`

Default: `""` · Settings > S3: yes

The environment New bucket starts with. Empty, or not on the list of tags: the first environment there is.

Example: `default_environment = "dev"`

### `default_sensitivity`

Default: `""` · Settings > S3: no

The sensitivity New bucket starts with. Empty: none, the person picks.

Example: `default_sensitivity = "internal"`

### `default_retention`

Default: `""` · Settings > S3: yes

When S3 deletes a new bucket's files, as New bucket starts: `never`, a preset name or a number of days (digits 0-9 only). Empty: `never`, or the first preset where `never_delete` is off.

Example: `default_retention = "standard"`

### `never_delete`

Default: `true` · Settings > S3: yes

Whether a bucket may keep its files until someone deletes them (`never`). Off: every new bucket names a preset or a number of days, for a company that must delete files after a set time. A bucket that already keeps its files is not changed.

Example: `never_delete = false`

### `default_storage`

Default: `"smart"` · Settings > S3: yes

Where a new bucket's objects are kept: `smart` (Intelligent-Tiering from day 0), a `transition_presets` name, `CLASS:DAYS[+CLASS:DAYS]`, or `standard` (no moves).

Example: `default_storage = "ia"`

### `min_retention_days`

Default: `1` · Settings > S3: yes

The shortest retention a bucket may have, in days.

Example: `min_retention_days = 30`

### `max_retention_days`

Default: `3650` · Settings > S3: yes

The longest retention a bucket may have, in days (at least `min_retention_days`, at most 36500: 100 years).

Example: `max_retention_days = 2555`

### `retention_presets`

Default: `{ short = 30, standard = 365, long = 2555 }` · Settings > S3: yes

Named retentions offered on New bucket, in days.

Example: `retention_presets = { month = 30, year = 365 }`

### `old_version_days`

Default: `7` · Settings > S3: yes

Days S3 keeps an object's earlier versions before the lifecycle rule removes them. Changing it on buckets needs a yes and each bucket's repair plan.

Example: `old_version_days = 30`

### `unfinished_upload_days`

Default: `7` · Settings > S3: yes

Days before unfinished multipart uploads are cleaned up. Same yes as `old_version_days`.

Example: `unfinished_upload_days = 3`

### `layouts`

Default: `{}` · Settings > S3: yes

Folder layouts offered at creation, by name: a list of `folder` or `folder=days` (a folder's own, shorter expiry).

Example: `layouts = { lake = ["landing=30", "curated"] }`

### `transition_presets`

Default: `{ ia = "STANDARD_IA:30", instant = "GLACIER_IR:60", archive = "GLACIER:90", deep = "DEEP_ARCHIVE:180" }` · Settings > S3: no

Named storage moves offered on the Storage card and New bucket: `CLASS:DAYS[+CLASS:DAYS]`.

Example: `transition_presets = { cold = "GLACIER_IR:30+DEEP_ARCHIVE:365" }`

### `tiering_archive_days`

Default: `90` · Settings > S3: no

Days without a read before Intelligent-Tiering moves an object to Archive Access, when a request names none (90 to 730).

Example: `tiering_archive_days = 120`

### `tiering_deep_days`

Default: `180` · Settings > S3: no

Days without a read before Deep Archive Access (180 to 730, more than `tiering_archive_days`).

Example: `tiering_deep_days = 365`

## Tags

### `managed_by`

Default: `"tidewater-s3"` · Settings > S3: no

The `ManagedBy` tag value that marks a bucket this tool manages. Buckets marked `tidewater-buckets`, the value before, are still this tool's and keep it. While the AWS role is from an earlier setup file, new buckets get the old value too, until you update its stack. With a value of your own, change it only before the first bucket.

Example: `managed_by = "platform-team"`

### `extra_tags`

Default: `{}` · Settings > S3: no

Tags put on every bucket. Keys the tool writes itself are refused. Changing it needs a yes, and each bucket's repair plan.

Example: `extra_tags = { CostCenter = "cc-1234" }`

### `required_tags`

Default: `["Owner"]` · Settings > S3: no

Tag keys every new bucket must carry with a value. Used only on a computer with no list of tags (`tag_rules_file`); the list is in Settings, Tags in the console.

Example: `required_tags = ["Owner", "Project"]`

### `tag_suggestions`

Default: `[]` · Settings > S3: no

Quick picks for the tag rows on New bucket. Likewise only without the shared tag rules file.

Example: `tag_suggestions = ["project", "team"]`

### `tag_rules_file`

Default: `""` · Settings > S3: no

The one list of tags every Tidewater tool reads (Settings, Tags in the console). Empty: `TIDEWATER_TAGS_FILE`, else `~/.config/tidewater/tags/tags.toml`.

Example: `tag_rules_file = "~/tags.toml"`

### `cost_tags`

Default: `["Owner", "Project"]` · Settings > S3: yes

Tag keys `tw-s3 setup --cost-tags` turns on as cost allocation tags in billing (at most 20). Needs a yes.

Example: `cost_tags = ["Owner", "Project", "CostCenter"]`

## Owner list and groups

### `owner_people`

Default: `{}` · Settings > S3: yes

People offered in the Owner picker: slug (goes in the Owner tag and a personal bucket's name) to display name.

Example: `owner_people = { asmith = "Alex Smith" }`

### `owner_groups`

Default: `{}` · Settings > S3: yes

Groups offered in the Owner picker, likewise. A slug may not be in both tables.

Example: `owner_groups = { data-eng = "Data engineers" }`

### `owners_from_buckets`

Default: `true` · Settings > S3: yes

Also offer the owners already on managed buckets (from the last check).

Example: `owners_from_buckets = false`

### `owner_directory`

Default: `""` · Settings > S3: yes

`"identity-center"`: also offer every IAM Identity Center user and group (names and sign-in names). Empty: off.

Example: `owner_directory = "identity-center"`

### `identity_store_id`

Default: `""` · Settings > S3: no

The Identity Center store (`d-...`). Empty: the account's own Identity Center.

Example: `identity_store_id = "d-1234567890"`

### `identity_center_region`

Default: `""` · Settings > S3: no

Where to find the account's Identity Center. Empty: the first of `regions`.

Example: `identity_center_region = "eu-west-1"`

### `directory_refresh_hours`

Default: `24` · Settings > S3: yes

How long the kept Identity Center list and sign-in roles are used before they are read again (1 to 168).

Example: `directory_refresh_hours = 12`

### `group_grants`

Default: `false` · Settings > S3: yes

`true`: a group picked in Add access stays one grant naming the group's sign-in role (people who join later get access). `false`: each of the group's people today gets their own grant.

Example: `group_grants = true`

### `group_roles`

Default: `{}` · Settings > S3: yes

Group slug to the IAM role name its people sign in with (Settings > S3 > Groups). Two groups may not share a role.

Example: `group_roles = { data-eng = "AWSReservedSSO_DataEngineers_0123456789abcdef" }`

## The service, the console and the nightly check

### `plugin_id`

Default: `"buckets"` · Settings > S3: no

The tool's id in the console.

Example: `plugin_id = "s3-main"`

### `menu_label`

Default: `"Amazon S3"` · Settings > S3: yes

Its menu entry in the console (1 to 24 characters, on one line).

Example: `menu_label = "Buckets"`

### `serve_host`

Default: `"127.0.0.1"` · Settings > S3: no

Where `tw-s3 serve` listens.

Example: `serve_host = "0.0.0.0"`

### `serve_port`

Default: `21101` · Settings > S3: no

Its port.

Example: `serve_port = 21102`

### `serve_url`

Default: `""` · Settings > S3: no

How the console reaches the service. Empty: `http://serve_host:serve_port`.

Example: `serve_url = "http://tw-s3:21101"`

### `token_file`

Default: `"~/.config/tidewater-console/tokens/buckets.token"` · Settings > S3: no

The shared token file (owner-only), inside the console's folder so a console in a container can read it.

Example: `token_file = "~/.config/tidewater-console/tokens/s3.token"`

### `state_dir`

Default: `"~/.local/state/tidewater-buckets"` · Settings > S3: no

Where the nightly check's result, history and console-saved settings are kept.

Example: `state_dir = "/var/lib/tw-s3"`

### `check_time`

Default: `"02:30"` · Settings > S3: yes

When the nightly check runs (HH:MM, this computer's time). With the apt package the service runs it, and a time saved in Settings > S3 counts at once. From source, `tw-s3 install` writes a timer for it; Settings > S3 says when the timer runs at another time.

Example: `check_time = "04:00"`

### `stale_check_hours`

Default: `36` · Settings > S3: yes

After how many hours without a check the last result counts as old (1 to 720).

Example: `stale_check_hours = 48`

### `home_lead`

Default: `true` · Settings > S3: yes

Ask to lead the console's Home with the Overview's hero card.

Example: `home_lead = false`

### `console_url`

Default: `""` · Settings > S3: no

The free console `tw-s3 install` plugs into. Empty: `TIDEWATER_CONSOLE_URL`, else `http://127.0.0.1:21090`.

Example: `console_url = "http://127.0.0.1:8080"`

### `console_start`

Default: `["tidewater-console", "start"]` · Settings > S3: no

The console's own command, run by `tw-s3 install` when no console answers.

Example: `console_start = ["systemctl", "--user", "start", "tidewater-console"]`

### `aws_console_domain`

Default: `"console.aws.amazon.com"` · Settings > S3: no

The domain of a bucket page's Open in AWS console link (GovCloud and China domains also allowed).

Example: `aws_console_domain = "console.amazonaws-us-gov.com"`

### `sample`

Default: `false` · Settings > S3: no

`true`: serve made-up data with no AWS at all (like `tw-s3 serve --sample`); `tw-s3 install` then plugs in under the sample id.

Example: `sample = true`

## AWS access and what `tw-s3 setup` makes

### `account_id`

Default: `""` · Settings > S3: no

The one AWS account this settings file is for, twelve digits in quotes. Signed in to any other account (the wrong `--profile`, or another account's settings file), every command and page that uses AWS refuses before it reads or changes anything. Empty: the account in `role_arn` is meant; with neither set, any account is taken. `setup --org-role` is checked against `org_role_arn` instead, as it runs in the management account; `tw-s3 accounts` may also read the organization's list from there, when `org_role_arn` is set.

Example: `account_id = "111122223333"`

### `role_arn`

Default: `""` · Settings > S3: no

The narrow role every command switches to after signing in. Empty: your own sign-in as it is.

Example: `role_arn = "arn:aws:iam::111122223333:role/tidewater-buckets"`

### `endpoint_url`

Default: `""` · Settings > S3: no

Tests and development only: every AWS call goes to this address instead of AWS, like LocalStack on this machine.
https, or plain http only to localhost. A command says it once when this is on. Empty: AWS itself.

Example: `endpoint_url = "http://localhost:4566"`

### `role_name`

Default: `"tidewater-buckets"` · Settings > S3: no

The role `tw-s3 setup` makes (and switches to in each `org_accounts` account).

Example: `role_name = "tw-s3"`

### `role_trusted`

Default: `[]` · Settings > S3: no

IAM ARNs that may switch to the role, like the role of the computer Tidewater runs on or your own. Empty: only the computer Tidewater runs on, when it has its own sign-in. If it has none, setup stops and asks for a name.

Example: `role_trusted = ["arn:aws:iam::111122223333:role/admin"]`

### `kms_alias`

Default: `"alias/tidewater-buckets"` · Settings > S3: no

The alias of the KMS key `setup --kms` makes in each region.

Example: `kms_alias = "alias/s3-data"`

### `log_bucket_pattern`

Default: `"s3-access-logs-{account}-{region}"` · Settings > S3: no

The name of the access-log bucket `setup --log-buckets` makes per region (needs `{account}` and `{region}`).

Example: `log_bucket_pattern = "logs-{account}-{region}"`

### `log_retention_days`

Default: `365` · Settings > S3: no

How long access logs are kept, in days (1 to 3650).

Example: `log_retention_days = 90`

### `runner_user_name`

Default: `"tidewater-s3-runner"` · Settings > S3: no

The IAM user of the release image (Install button), whose one permission is switching to `role_name`.

Example: `runner_user_name = "tw-s3-runner"`

## Accounts, events and web apps

### `org_accounts`

Default: `{}` · Settings > S3: no

The All accounts tab: label to twelve-digit account number (quoted), home account included. The service must be able to switch to `role_name` in each.

Example: `org_accounts = { main = "111122223333", analytics = "444455556666" }`

### `org_accounts_from`

Default: `"settings"` · Settings > S3: no

`"organizations"`: All accounts also reads the account list from AWS Organizations (`ListAccounts`, read only), kept and read again every `org_refresh_hours`. `org_accounts` stays as the fallback and its labels win where both name an account; other accounts are labelled from their names. Suspended and closed accounts are left out and shown as such. `"settings"`: `org_accounts` only.

Example: `org_accounts_from = "organizations"`

### `org_role_arn`

Default: `""` · Settings > S3: no

The read-only role in the organization's management account (or a delegated administrator) the service switches to for the account list. Empty: the service's own sign-in. `tw-s3 setup --org-role` prints it.

Example: `org_role_arn = "arn:aws:iam::111122223333:role/tidewater-buckets-org-read"`

### `org_refresh_hours`

Default: `24` · Settings > S3: no

How long the kept account list is used before AWS Organizations is read again (1 to 168). A failed read is tried again after an hour; `tw-s3 accounts --refresh` reads it now.

Example: `org_refresh_hours = 6`

### `org_role_name`

Default: `"tidewater-buckets-org-read"` · Settings > S3: no

The name `tw-s3 setup --org-role` gives the read-only role in the management account. It may only list the organization's accounts.

Example: `org_role_name = "s3-org-read"`

### `org_trusted`

Default: `[]` · Settings > S3: no

IAM ARNs that may switch to the org read role: the service's own sign-in, which is in another account. Empty: `role_trusted`; with both empty, setup plans no role and says so.

Example: `org_trusted = ["arn:aws:iam::444455556666:role/tw-s3-service"]`

### `grant_accounts`

Default: `[]` · Settings > S3: no

Other accounts `tw-s3 grant` may give access to (quoted twelve-digit numbers).

Example: `grant_accounts = ["444455556666"]`

### `event_accounts`

Default: `[]` · Settings > S3: no

Other accounts whose queues, topics and functions may receive event notifications.

Example: `event_accounts = ["444455556666"]`

### `cors_any_origin`

Default: `false` · Settings > S3: no

`true`: CORS may allow any website (`"*"`). Otherwise websites are named one by one.

Example: `cors_any_origin = true`

### `cors_max_age_seconds`

Default: `3600` · Settings > S3: no

How long browsers may keep a CORS answer, in seconds (0 to 86400).

Example: `cors_max_age_seconds = 600`

### `access_point_pattern`

Default: `"{project}-{environment}-{point}"` · Settings > S3: no

How a new access point is named (`tw-s3 access-point NAME add AP`): `{point}` is the short name given, and
`{project}` (a personal bucket's owner), `{environment}`, `{owner}` and `{bucket}` come from the bucket; otherwise lower
case letters, digits and hyphens. S3 allows 3 to 50 characters. With the default, a bucket without a project or environment
names its points `{owner}-{point}`. Points you already have keep their names, also when you change this.

Example: `access_point_pattern = "{environment}-{owner}-{point}"`

## Replication and backups

### `replication_role_name`

Default: `"tidewater-s3-replication"` · Settings > S3: no

The role S3 copies with, made by `setup --replication`.

Example: `replication_role_name = "s3-replication"`

### `replication_role_arn`

Default: `""` · Settings > S3: no

That role's ARN (setup prints it).

Example: `replication_role_arn = "arn:aws:iam::111122223333:role/tidewater-s3-replication"`

### `replication_accounts`

Default: `[]` · Settings > S3: no

Other accounts replication may copy to.

Example: `replication_accounts = ["444455556666"]`

### `replication_transfer_cents_per_gb`

Default: `2` · Settings > S3: no

Data transfer between regions, list price in cents per GB, shown in each plan (0 to 100).

Example: `replication_transfer_cents_per_gb = 9`

### `backup_role_name`

Default: `"tidewater-buckets-backup"` · Settings > S3: no

The AWS Backup role made by `setup --backups`.

Example: `backup_role_name = "s3-backup"`

### `backup_role_arn`

Default: `""` · Settings > S3: no

That role's ARN (setup prints it).

Example: `backup_role_arn = "arn:aws:iam::111122223333:role/tidewater-buckets-backup"`

### `backup_vault`

Default: `"tidewater-buckets"` · Settings > S3: no

The backup vault made in each region.

Example: `backup_vault = "s3-vault"`

### `backup_cents_per_gb_month`

Default: `5` · Settings > S3: no

S3 backup storage list price, cents per GB-month, shown in each backup plan.

Example: `backup_cents_per_gb_month = 6`

## Reports, costs and size alerts

### `inventory_prefix`

Default: `"inventory"` · Settings > S3: no

The folder in the region's access-log bucket that inventory reports go to.

Example: `inventory_prefix = "s3-inventory"`

### `storage_lens_prefix`

Default: `"storage-lens"` · Settings > S3: no

The folder in the default region's access-log bucket for the free Storage Lens daily report (must differ from `inventory_prefix`).

Example: `storage_lens_prefix = "lens"`

### `storage_lens_report`

Default: `true` · Settings > S3: no

`setup --log-buckets` turns the free daily report on with the log bucket. `false`: left off, and the Overview's Hidden cost says so.

Example: `storage_lens_report = false`

### `access_log_reads`

Default: `true` · Settings > S3: no

After the nightly check, read each managed bucket's new access-log files (under `s3/BUCKET/` in its region's access-log bucket) and keep only counts and dates: reads and writes a day, and the last day it was read. The Overview's Forgotten tile and `tw-s3 reads` show it. `setup` gives the role read access to those folders only. `false`: not read, and the role gets no such access.

Example: `access_log_reads = false`

### `forgotten_after_days`

Default: `90` · Settings > S3: no

A managed bucket no one has read in this many days is forgotten (7 to 3650). Reads by the tool's own backup and replication roles do not count.

Example: `forgotten_after_days = 180`

### `exposure_weights`

Default: `{ public_blocked = 40, own_account = 25, tls_only = 20, encrypted = 15 }` · Settings > S3: no

The Exposure score's weight for each of its four checks, whole numbers 0 to 100: `public_blocked` (Block Public Access on), `own_account` (no other account or anyone let in by the bucket policy, its ACL or an access point open to anyone), `tls_only` (requests without TLS refused) and `encrypted` (default encryption, with KMS where asked). A check left out of a table you write keeps its default; 0 leaves it out of the score. The Overview's Exposure card and `tw-s3 exposure` use it.

Example: `exposure_weights = { tls_only = 30, encrypted = 5 }`

### `share_link_max_hours`

Default: `168` · Settings > S3: no

The longest a share link (`tw-s3 link`) may last, in hours: 1 to 168 (S3's own limit for a presigned link is 7 days). A link lasts 24 hours unless `--hours` says otherwise, and never longer than the signer's own sign-in.

Example: `share_link_max_hours = 24`

### `scan_buckets`

Default: `[]` · Settings > S3: no

Exact bucket names for the separate GuardDuty role. An empty list skips scanner setup.

Example: `scan_buckets = ["example-bucket"]`

### `scan_cents_per_gb`

Default: `9` · Settings > S3: no

Estimated cents per GB scanned, excluding charges per object and requests.

Example: `scan_cents_per_gb = 12`

### `scan_deny_threats`

Default: `false` · Settings > S3: yes

Block files a malware scan marked as a threat (tagged THREATS_FOUND): no one can open or download them. It has no field on the
settings page. The plan "Block in all scanned buckets", under Needs you when a scan found a threat, turns it on and adds the
rule to every bucket with scanning on. Set here by hand, it only counts for a bucket's next `tw-s3 scan NAME on`.

Example: `scan_deny_threats = true`

### `network_default`

Default: `{}` · Settings > S3: no

Network-only access for new buckets (`tw-s3 network`): a table from data sensitivity to `"vpce:ID[,ID]"` (VPC endpoint ids) or `"vpc:ID[,ID]"` (VPC ids, through their S3 endpoints), at most 10 ids. A new bucket of that sensitivity is reachable only from them; the tool's, backup and replication roles and AWS services never are refused. Empty: new buckets are reachable from any network. Buckets already made keep what they have; `tw-s3 network NAME only|any` changes one.

Example: `network_default = { restricted = "vpce:vpce-0a1b2c3d4e5f60718" }`

### `express_cents_per_hundred_gb`

Default: `1100` · Settings > S3: no

Estimated S3 Express One Zone storage cost in cents per 100 GB per month. At the default, each region's own list price is used, and 1100 only where the region's price is not known. Any other number is used in every region.

Example: `express_cents_per_hundred_gb = 1200`

### `tables_unreferenced_days`

Default: `3` · Settings > S3: no

New table buckets (`tw-s3 tables new`): unreferenced file removal marks files no table refers to as noncurrent after this many days (1 to 3650). `--unreferenced-days` changes it for one bucket.

Example: `tables_unreferenced_days = 7`

### `tables_noncurrent_days`

Default: `10` · Settings > S3: no

New table buckets: noncurrent files are deleted this many days later (1 to 3650). Deleted files cannot be brought back.

Example: `tables_noncurrent_days = 30`

### `tables_storage_class`

Default: `"standard"` · Settings > S3: no

The storage class of new tables in a new table bucket: `standard` or `intelligent-tiering`.

Example: `tables_storage_class = "intelligent-tiering"`

### `tables_cents_per_hundred_gb_month`

Default: `265` · Settings > S3: no

The table bucket plan's cost note: S3 Tables storage list price per 100 GB a month, in whole cents (265 is $0.0265/GB).

Example: `tables_cents_per_hundred_gb_month = 300`

### `stats_refresh_hours`

Default: `24` · Settings > S3: yes

How often the Overview's storage numbers are read again, in hours (1 to 168). The service reads on its own, page open or not, and calls CloudWatch (about a cent per thousand numbers) only until the new day's numbers are in.

Example: `stats_refresh_hours = 6`

### `request_metrics_offer`

Default: `true` · Settings > S3: yes

`false`: bucket pages stop offering paid request metrics and a plan to turn them on is refused. Turning them off is always offered.

Example: `request_metrics_offer = false`

### `request_metrics_cents_per_month`

Default: `480` · Settings > S3: yes

The most request metrics cost per bucket per month, in cents, shown before anyone turns them on (0 to 100000).

Example: `request_metrics_cents_per_month = 500`

### `monthly_budget_dollars`

Default: `0` · Settings > S3: yes

The Overview's monthly S3 budget in whole dollars. 0: no budget bar.

Example: `monthly_budget_dollars = 250`

### `tip_min_saving_cents`

Default: `100` · Settings > S3: yes

A savings tip shows only when it could save at least this much a month, in cents.

Example: `tip_min_saving_cents = 500`

### `tip_growth_percent`

Default: `20` · Settings > S3: no

The "earlier versions" tip needs the size to grow by this much over the Overview's window (1 to 1000).

Example: `tip_growth_percent = 50`

### `size_limit_gb`

Default: `0` · Settings > S3: yes

A size limit for every bucket, in GB. 0: none. Over it, the Overview and Needs you say so; nothing is blocked.

Example: `size_limit_gb = 1000`

### `size_limits`

Default: `{}` · Settings > S3: no

Bucket name to its own limit in GB. A bucket's `TwSizeLimitGB` tag (`tw-s3 limit`) wins over this.

Example: `size_limits = { crm-prod-use1-a7f3 = 500 }`

### `size_warn_percent`

Default: `90` · Settings > S3: yes

The Overview warns when a bucket reaches this share of its limit (1 to 100).

Example: `size_warn_percent = 80`
