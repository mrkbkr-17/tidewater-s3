"""Settings: every choice a buyer might change, with a sensible, neutral default.

Read from a TOML file (`--settings path`, or the file named by TW_S3_SETTINGS), then
environment overrides named TW_S3_ plus the setting in capitals (for example
TW_S3_MANAGED_BY; a list is comma-separated, a table is JSON). Anything left out keeps its
default. Reading and type checks are the kit's (tidewater_toolkit.settings); the checks below are
this tool's own. The guardrails (public access blocked, ACLs
off, TLS 1.2 or newer, versioning on, encryption on) are not settings: they are
fixed in recipe.py so no setting can loosen them.
"""

from __future__ import annotations

import contextlib
import dataclasses
import difflib
import json
import os
import re
import stat
import tomllib
import unicodedata
from dataclasses import dataclass, field, fields
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Callable, Iterable

from tidewater_toolkit import settings as kit
from tidewater_toolkit.settings import AdminOnly, SettingsError
from tidewater_toolkit.strict_json import too_deep

from .depth import doc_too_deep
from . import partitions as PARTITIONS
from .keep import keep_owner, write_whole
from .shown import composed as tag_composed, length as tag_length

MARK, OLD_MARK = "tidewater-s3", "tidewater-buckets"      # the ManagedBy value of what S3 makes, and the one before it (mark.py)

__all__ = ["ANY_REGION", "Settings", "SettingsError", "from_dict", "load_settings", "region_table", "validate"]

SETTINGS_ENV = "TW_S3_SETTINGS"
ENV_PREFIX = "TW_S3_"
# The Debian package's settings file, the service's state folder and the folder where each person's own notes go.
PACKAGED = Path("/etc/tidewater/s3/settings.toml")
SERVICE_STATE = Path("/var/lib/tidewater/s3/state")
PEOPLE = Path("/var/lib/tidewater/people/s3")
# Commercial AWS regions only (like us-east-1, eu-central-2, mx-central-1). GovCloud, China and the
# isolated partitions use other ARNs and sign-ins, so they are refused rather than half supported.
REGION_RE = re.compile(r"^(?!cn-)[a-z]{2}-[a-z]+-[0-9]{1,2}$")
ANY_REGION = "*"
# A folder: one to three lowercase slugs joined by "/", optionally "=days" (its own, shorter expiry).
FOLDER_SPEC_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*(/[a-z0-9]+(-[a-z0-9]+)*){0,2}([=:][0-9]{1,5})?$")
SLUG_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
TAG_ONE = r"[\w .:/=+@-]"          # a character S3 takes in a tag
TAG_KEY_RE = re.compile(TAG_ONE + "+")
TAG_VALUE_RE = re.compile(TAG_ONE + "*")
TAG_KEY_MAX = 128
TAG_VALUE_MAX = 256
# The longest retention a setting may allow: 100 years (the longest S3 Object Lock keeps an object; the console's
# Longest retention field stops there too).
MAX_RETENTION_DAYS = 36500
# Files kept until someone deletes them, the default. A number longer than any retention, so every "is it shorter" question answers itself; the tag, plans and answers say the word.
NEVER = 1_000_000
NEVER_WORD = "never"
NAME_FIELDS = {"environment", "owner", "purpose", "account", "region", "scope", "project", "region_short", "code"}


@dataclass(frozen=True)
class Settings:
    """Every setting of the tool with its default. A settings file or a TW_S3_* variable changes them; validate() checks them."""

    # Names: {scope} is the project's name, or the owner's for a personal bucket;
    # {region_short} is like use1; {code} is 4 random letters and digits. The pattern needs who it is for
    # ({scope}, {project} or {owner}) and something that keeps names apart ({code} or {account}).
    # Also allowed: {environment}, {region}, {purpose} (older buckets' word). Older pattern, for example:
    # "{environment}-{owner}-{purpose}-{account}-{region}". Existing buckets keep their names.
    # Since the shared naming rule: the naming file every Tidewater tool reads
    # (naming_file; empty: TIDEWATER_NAMING_FILE, else ~/.config/tidewater/naming/naming.toml; the console's
    # Settings > Naming page edits it) wins when it has an [s3] pattern; this is the fallback.
    name_pattern: str = "{scope}-{environment}-{region_short}-{code}"
    reserved_names: tuple[str, ...] = ()
    # Choices offered on a request. Sensitivities are listed from least to most sensitive:
    # a change may move a bucket up the list, never down.
    environments: tuple[str, ...] = ("dev", "qa", "prod")
    sensitivities: tuple[str, ...] = ("public", "internal", "confidential", "restricted")
    # Sensitivities that must use a customer-managed KMS key in the bucket's region.
    kms_sensitivities: tuple[str, ...] = ("confidential", "restricted")
    # Regions buckets may be made in; the first is the default. "*" after it allows any
    # commercial region (a KMS-encrypted bucket still needs a key named for its region).
    regions: tuple[str, ...] = ("us-east-1",)
    # One KMS key ARN per region (a KMS key works only in its own region).
    event_accounts: tuple[str, ...] = ()
    grant_accounts: tuple[str, ...] = ()
    kms_keys: dict[str, str] = field(default_factory=dict)
    # One access-log bucket per region (S3 logs only to a bucket in the same region).
    access_log_buckets: dict[str, str] = field(default_factory=dict)
    # Retention.
    min_retention_days: int = 1
    max_retention_days: int = 3650
    # False: every new bucket must delete its files after some days (never is not offered, nor taken).
    never_delete: bool = True
    retention_presets: dict[str, int] = field(default_factory=lambda: {"short": 30, "standard": 365, "long": 2555})
    old_version_days: int = 7
    unfinished_upload_days: int = 7
    # Folder layouts offered at creation, by name: lists of "folder" or "folder=days".
    transition_presets: dict[str, str] = field(default_factory=lambda: {
        "ia": "STANDARD_IA:30", "instant": "GLACIER_IR:60",
        "archive": "GLACIER:90", "deep": "DEEP_ARCHIVE:180"})
    layouts: dict[str, list[str]] = field(default_factory=dict)
    # Tags. ManagedBy marks a bucket this tool manages: the tags are the record.
    # The two marks of this tool are one: which of them new things get follows the AWS role (mark.py).
    managed_by: str = MARK
    extra_tags: dict[str, str] = field(default_factory=dict)
    # The /v1/ service (tw-s3 serve) and the console it plugs into.
    plugin_id: str = "buckets"
    menu_label: str = "Amazon S3"                   # the plug-in's own menu entry in the console
    serve_host: str = "127.0.0.1"
    serve_port: int = 21101
    serve_url: str = ""                      # how the console reaches the service; default http://host:port
    # Inside the console's own settings folder, so the console (which may run in a container that sees
    # only that folder) can read it at the same ~ path. Owner-only.
    token_file: str = "~/.config/tidewater-console/tokens/buckets.token"
    # The nightly check: where its last result is kept, when it runs, when it counts as old.
    state_dir: str = "~/.local/state/tidewater-buckets"
    check_time: str = "02:30"
    stale_check_hours: int = 36
    # The Overview's storage numbers (CloudWatch, about a cent per thousand numbers read): how often
    # they are read again. The cost estimate uses list prices per storage type (stats.py).
    # Once a day, as AWS makes new daily numbers once a day.
    stats_refresh_hours: int = 24
    express_cents_per_hundred_gb: int = 1100
    # What request metrics cost per bucket per month at most, in cents, shown before anyone turns
    # them on: 16 CloudWatch metrics at $0.30 each, charged only for hours with requests.
    request_metrics_cents_per_month: int = 480
    # The one AWS account these settings are for (account_guard.py): a sign-in for another account is refused before
    # anything is read or changed. Empty: the account in role_arn; with neither, any account.
    account_id: str = ""
    # AWS access. role_arn: the narrow role `tw-s3 setup` makes; when set, every command signs in
    # as the person and then switches to it. Empty: the person's own sign-in is used as it is.
    role_arn: str = ""
    # Tests and development only: every AWS call goes to this address instead of AWS, like LocalStack on this
    # machine (http://localhost:4566). https, or http only to localhost. Empty: AWS itself.
    endpoint_url: str = ""
    org_accounts: dict[str, str] = field(default_factory=dict)  # console label -> account number
    # All accounts from AWS Organizations (org.py): "settings" (org_accounts only) or "organizations" (the
    # organization's account list, read daily, plus org_accounts, whose labels win). org_role_arn: the read-only role
    # in the management account (or a delegated administrator) that may list accounts; empty: the own sign-in.
    org_accounts_from: str = "settings"
    org_role_arn: str = ""
    org_refresh_hours: int = 24
    # What `tw-s3 setup --org-role` plans in the management account: the role's name and who may switch to it
    # (IAM ARNs; empty: role_trusted).
    org_role_name: str = "tidewater-buckets-org-read"
    org_trusted: tuple[str, ...] = ()
    # What `tw-s3 setup` makes (dry run unless --apply).
    role_name: str = "tidewater-buckets"
    role_trusted: tuple[str, ...] = ()       # who may switch to the role (IAM ARNs); empty: its computers, else this account
    kms_alias: str = "alias/tidewater-buckets"   # the KMS key it makes in each region (--kms)
    log_bucket_pattern: str = "s3-access-logs-{account}-{region}"   # the access-log bucket per region (--log-buckets)
    log_retention_days: int = 365
    # The free console this tool plugs into (`tw-s3 install`). Empty: TIDEWATER_CONSOLE_URL, else
    # http://127.0.0.1:21090. console_start: the console's own command to start it when none answers.
    console_url: str = ""
    # The AWS console's domain for a bucket's "Open in AWS console" link (GovCloud: console.amazonaws-us-gov.com).
    aws_console_domain: str = "console.aws.amazon.com"
    console_start: tuple[str, ...] = ("tidewater-console", "start")

    kms_everywhere: bool = False
    account_regional_names: bool = False
    # Backups (opt-in per bucket, AWS Backup). `tw-s3 setup --backups` makes the backup role (whose
    # ARN goes in backup_role_arn) and a vault of this name in each region. The price is shown in
    # each backup plan: S3 backup storage list price, in cents per GB-month.
    backup_role_name: str = "tidewater-buckets-backup"
    backup_role_arn: str = ""
    backup_vault: str = "tidewater-buckets"
    backup_cents_per_gb_month: int = 5
    # Cost tags and savings tips. `tw-s3 setup --cost-tags` turns these tag keys on as cost allocation
    # tags in billing (in the organization's management account), so bills can be split by them.
    # A savings tip is shown when it could save at least tip_min_saving_cents a month; the "old versions"
    # tip needs the size to grow by tip_growth_percent over the Overview's window.
    cost_tags: tuple[str, ...] = ("Owner", "Project")
    # Tags: keys every new bucket must carry with a value. The New bucket
    # form shows them as rows with the key locked (Owner follows the Owner field). Keys the tool writes itself
    # (Owner, Environment, ...) are always there. tag_suggestions: quick picks for the tag rows.
    # Since the shared tag rules: the rules file every Tidewater tool
    # reads (tag_rules_file; empty: TIDEWATER_TAGS_FILE, else ~/.config/tidewater/tags/tags.toml; the console's
    # Settings > Tags page edits it) wins; these two are the fallback when there is no such file.
    required_tags: tuple[str, ...] = ("Owner",)
    tag_suggestions: tuple[str, ...] = ()
    tag_rules_file: str = ""
    naming_file: str = ""
    tip_min_saving_cents: int = 100
    # The Overview's monthly S3 budget in whole dollars (storage estimate against it; amber when over).
    # 0: no budget, the cost card shows the figure without a bar.
    monthly_budget_dollars: int = 0
    tip_growth_percent: int = 20
    # Size alerts. S3 has no size quota: a limit only makes the Overview and Needs you say so when a
    # bucket is over it; nothing is blocked. A bucket's own limit is its TwSizeLimitGB tag (tw-s3 limit);
    # else size_limits names it (bucket name to GB); else size_limit_gb (0: none). The Overview also says
    # when a bucket reaches size_warn_percent of its limit.
    size_limit_gb: int = 0
    size_limits: dict[str, int] = field(default_factory=dict)
    size_warn_percent: int = 90
    # CORS (tw-s3 cors): websites are named one by one; "*" (any website) only when this allows it.
    # How long browsers may keep a CORS answer, in seconds.
    cors_any_origin: bool = False
    cors_max_age_seconds: int = 3600
    # S3 Access Points (tw-s3 access-point): a new point's name from its short name and the bucket's tags; uses
    # {point} and any of {project}, {environment}, {owner}, {bucket}. S3 allows 3 to 50 lower case letters, digits, hyphens.
    # A bucket without a project or environment goes by the earlier default (access_points.OLD_PATTERN).
    access_point_pattern: str = "{project}-{environment}-{point}"
    # Owner picker (New bucket and Change forms, tw-s3 owners): known people and groups, slug -> display
    # name (the slug is what goes in the Owner tag and a new bucket's name). owners_from_buckets also
    # offers the owners already on managed buckets (from the last check). A typed slug is always accepted.
    owner_people: dict[str, str] = field(default_factory=dict)
    owner_groups: dict[str, str] = field(default_factory=dict)
    owners_from_buckets: bool = True
    # Owner list from AWS IAM Identity Center (directory.py): "identity-center" also offers every user and
    # group there (names and sign-in names), read at most every directory_refresh_hours and kept in the state folder.
    # identity_store_id (d-...) names the directory; empty: the account's own Identity Center, found in
    # identity_center_region (empty: the first region). The tool's role needs three read permissions (setup).
    owner_directory: str = ""
    identity_store_id: str = ""
    identity_center_region: str = ""
    directory_refresh_hours: int = 24
    # Access card, a group picked in Add access: off (the default),
    # the group's people today each get their own grant, as before; on, the group stays one grant naming the
    # group's sign-in role (people who join later get it). Group grants already made are listed and removable
    # either way.
    group_grants: bool = False
    # Settings > S3 > Groups: each Identity Center group (by its slug in the
    # Owner list) -> the IAM role name its people sign in to this account with (listed from iam:ListRoles; setup
    # statement ListRolesAndUsers). With group_grants on, a group with no role here cannot be picked in Add access.
    group_roles: dict[str, str] = field(default_factory=dict)
    # Replication (tw-s3 replicate). `tw-s3 setup --replication` makes the role S3 uses to copy
    # (its ARN goes in replication_role_arn). Copies to another account only to accounts listed here.
    # Data transfer between regions, list price in cents per GB, shown in each plan.
    replication_role_name: str = "tidewater-s3-replication"
    replication_role_arn: str = ""
    replication_accounts: tuple[str, ...] = ()
    replication_transfer_cents_per_gb: int = 2
    # Archive tiers (tw-s3 tiering): the days without a read before Intelligent-Tiering archives an
    # object, when the request names none (Archive Access 90-730, Deep Archive Access 180-730).
    # Inventory reports (tw-s3 inventory) go to the region's access-log bucket under inventory_prefix.
    tiering_archive_days: int = 90
    tiering_deep_days: int = 180
    inventory_prefix: str = "inventory"
    # S3 Storage Lens's free daily report (Hidden cost on the Overview) goes to the default region's
    # access-log bucket under this folder (lens.py; turned on by a plan the person confirms).
    storage_lens_prefix: str = "storage-lens"
    # On by default: setup --log-buckets turns the free report on with the log bucket.
    # False: setup leaves it off and the Overview's Hidden cost says it is turned off.
    storage_lens_report: bool = True
    # Forgotten buckets (forgotten.py): after the nightly check, read each managed bucket's new access-log files
    # (counts and dates only) for its last read. A bucket nobody read in forgotten_after_days is forgotten.
    # False: not read (setup leaves the role without the log folders' read).
    access_log_reads: bool = True
    forgotten_after_days: int = 90
    # Exposure score (exposure.py): each check's weight (public_blocked, own_account, tls_only, encrypted; whole
    # numbers 0 to 100). A check left out keeps its default (40, 25, 20, 15); 0 leaves it out of the score.
    exposure_weights: dict[str, int] = field(default_factory=lambda: {
        "public_blocked": 40, "own_account": 25, "tls_only": 20, "encrypted": 15})
    # Files on the person's own sign-in (tw-s3 files, get, put, link): the longest a share link may last,
    # in hours (1 to 168, S3's own limit for a presigned link). A link lasts 24 hours unless --hours says otherwise.
    share_link_max_hours: int = 168
    # GuardDuty upload scanning. Only the named buckets enter scanner setup.
    scan_buckets: tuple[str, ...] = ()
    scan_cents_per_gb: int = 9
    scan_deny_threats: bool = False
    # Network-only access (tw-s3 network): new buckets of these sensitivities are reachable only from the
    # named VPC endpoints or VPCs, like restricted = "vpce:vpce-0a1b2c3d4e5f60718" (several ids with commas, or
    # "vpc:vpc-..."). Empty (the default): new buckets are reachable from any network. Buckets already made keep
    # what they have; tw-s3 network NAME only|any changes one.
    network_default: dict[str, str] = field(default_factory=dict)
    # Table buckets (tw-s3 tables): unreferenced-file removal for new table buckets (files no table refers
    # to are marked noncurrent after the first number of days and deleted after the second), the storage class of
    # new tables (standard or intelligent-tiering), and the plan's cost note (S3 Tables storage list price per
    # 100 GB a month, whole cents: 265 is $0.0265/GB).
    tables_unreferenced_days: int = 3
    tables_noncurrent_days: int = 10
    tables_storage_class: str = "standard"
    tables_cents_per_hundred_gb_month: int = 265
    # The container image (Install button): the IAM user whose one permission is switching to role_name.
    runner_user_name: str = "tidewater-s3-runner"
    # Sample mode (tw-s3 serve --sample): serve made-up data for demos, with no AWS at all (sample.py).
    # The regions, keys, log buckets and accounts above are replaced by made-up ones while it runs.
    sample: bool = False
    # Home (the console's contract, section 4): ask to lead the console's Home with the Overview's hero card.
    home_lead: bool = True
    # New bucket defaults: what the form starts with. Empty: the first
    # environment, no sensitivity (the person picks); files are never deleted
    # (the first retention preset where never_delete is off).
    default_environment: str = ""
    default_sensitivity: str = ""
    default_retention: str = ""
    # Where a new bucket's objects are kept: a transition preset name, "smart" (Intelligent-Tiering from day 0,
    # always offered), CLASS:DAYS[+CLASS:DAYS], or "standard" (no moves). The New bucket form and tw-s3 new start with it.
    default_storage: str = "smart"
    # Request metrics (paid CloudWatch metrics per bucket): whether bucket pages offer turning them on. Each
    # turn-on is still its own plan with its price, confirmed first; turning them off is always offered.
    request_metrics_offer: bool = True

    @property
    def marks(self) -> tuple[str, ...]:
        """The ManagedBy values that say a thing is this tool's: the one in use, and with it the one from before."""
        return (MARK, OLD_MARK) if self.managed_by in (MARK, OLD_MARK) else (self.managed_by,)

    @property
    def kms_required(self) -> tuple[str, ...]:
        """The sensitivities whose new buckets need a KMS key: all of them with kms_everywhere."""
        return self.sensitivities if self.kms_everywhere else self.kms_sensitivities

    def creation_pattern(self, pattern: str) -> str:
        """The pattern a new name is made from: with account_regional_names it ends as AWS wants, -account-region-an."""
        if not self.account_regional_names:
            return pattern
        prefix = pattern.removesuffix("-an").removesuffix("-{region}").removesuffix("-{account}")
        return prefix + "-{account}-{region}-an"

    @property
    def base_url(self) -> str:
        """Where the console reaches this service: serve_url, else the host and port it listens on."""
        return self.serve_url or f"http://{self.serve_host}:{self.serve_port}"

    @property
    def storage_prices(self) -> dict[str, float]:
        """Overrides in dollars per GB-month, in every region. The high-speed price is one only when it is not the default:
        with the default, each region has its own (prices.EXPRESS_CENTS), and a region not listed there costs the default."""
        if self.express_cents_per_hundred_gb == Settings.express_cents_per_hundred_gb:
            return {}
        return {"ExpressOneZoneStorage": self.express_cents_per_hundred_gb / 10000}

    @property
    def new_retention(self) -> str:
        """How long a new bucket keeps files when nobody says: never deleted, unless the settings say otherwise."""
        return self.default_retention or (NEVER_WORD if self.never_delete else next(iter(self.retention_presets), ""))

    @property
    def default_region(self) -> str:
        """The first region of the settings, taken when none is named."""
        return self.regions[0]

    def allows_region(self, region: str) -> bool:
        """Whether a bucket may be in this region: one the settings name, or any real one when they hold "*"."""
        return region in self.regions or (ANY_REGION in self.regions and bool(REGION_RE.fullmatch(region)))

    def to_dict(self) -> dict[str, Any]:
        """The settings as plain values, for JSON answers."""
        return kit.to_dict(self)


# Settings earlier versions had and this one does not, and why. A settings file that still has them loads without them;
# the command says so each time, and `tw-s3 settings --upgrade` turns their lines into comments (upgrade.py).
_FEATURE_GONE = "what it set was taken out of tw-s3"
_FILES_ROLE_GONE = ("Files now open with each person's own AWS sign-in. If setup made a role named tidewater-s3-files, nothing uses it any "
                    "more. You can delete it in AWS, under IAM, Roles.")
RETIRED = {
    "change_roles": "the console is only for admins now, and an admin may change everything in S3",
    "console_section": "S3 has its own menu entry now, and menu_label changes its name",
    **dict.fromkeys(("files_role", "files_role_name"), _FILES_ROLE_GONE),
    **dict.fromkeys(("website_sensitivities", "website_price_class", "website_cents_per_hundred_gb",
                     "website_cents_per_million_requests", "website_wait_minutes"), _FEATURE_GONE),
    **dict.fromkeys(("connect_template_url", "overview_d", "overview_needs_you"), _FEATURE_GONE),
}


def retired_keys(data: dict[str, Any]) -> list[tuple[str, str | None]]:
    """The retired settings a file's table holds, each with the group table it is in (None: no group). A table of
    that name is not one: it may hold settings still in use, so it is checked like any other group."""
    known = {f.name for f in fields(Settings)}
    out: list[tuple[str, str | None]] = []
    for key, value in data.items():
        if isinstance(value, dict):
            if key not in known:
                out += [(k, key) for k, v in value.items() if k in RETIRED and not isinstance(v, dict)]
        elif key in RETIRED:
            out.append((key, None))
    return out


def without_retired(data: dict[str, Any]) -> dict[str, Any]:
    """data without its retired settings; everything else as it is."""
    gone = set(retired_keys(data))
    return {k: {n: x for n, x in v.items() if (n, k) not in gone} if isinstance(v, dict) else v
            for k, v in data.items() if (k, None) not in gone}


def _unknown(key: str, known: set[str], group: str | None = None) -> SettingsError:
    e = _unknown_words(key, known, group)
    e.setting = key            # type: ignore[attr-defined]   # for the line it is on (where_in_file)
    e.group = group            # type: ignore[attr-defined]
    return e


def _unknown_words(key: str, known: set[str], group: str | None = None) -> SettingsError:
    # A group's name shows as written, or escaped when it holds a line break or a direction change.
    where = f" (in [{group if plain_text(group) else repr(group)[1:-1]}])" if group else ""
    near = difflib.get_close_matches(key.lower().replace("-", "_").strip(), sorted(known), n=1, cutoff=0.75)
    hint = f"; did you mean {near[0]}?" if near else ""
    return SettingsError(f"unknown setting {key!r}{where}{hint}")


def check_keys(data: dict[str, Any]) -> None:
    """Name the unknown setting itself, inside a group table too, with the nearest real name (a typo, a
    capital or a hyphen); the kit's reader names only the group."""
    known = {f.name for f in fields(Settings)}
    for key, value in data.items():
        if key in known:
            continue
        if isinstance(value, dict):
            for inner in value:
                if inner not in known:
                    raise _unknown(str(inner), known, key)
            continue
        raise _unknown(str(key), known)


def from_dict(data: dict[str, Any], base: Settings | None = None) -> Settings:
    """Settings from a table of values (flat or grouped), checked."""
    check_keys(data)
    return kit.from_dict(Settings, data, base, validate)


def pattern_hyphen_problem(pattern: str) -> str | None:
    """Plain words for a name pattern every name of which would be refused (names never start or end with a
    hyphen, nor hold two in a row), else None. Field values are never empty and never start or end with one."""
    if pattern.startswith("-") or pattern.endswith("-") or "--" in pattern:
        return "must not start or end with a hyphen or hold two in a row: every name made from it would be refused"
    return None


# The middle word of every AWS commercial region name (us-east-1, ap-southeast-2, ca-central-1, mx-central-1, ...).
# A name with another word is a typo (us-eest-1) that AWS would refuse at the first call, so it is refused here.
# The toolkit's naming.REGION_WORDS has the same words in another order. This order stays: it is the order of the regions in
# "did you mean us-east-1 or us-west-1".
REGION_WORDS = ("east", "west", "north", "south", "central", "northeast", "northwest", "southeast", "southwest")
# Endings S3 uses for other things (access point aliases, table buckets): never a bucket's name.
BUCKET_RESERVED_ENDS = ("-s3alias", "--ol-s3", ".mrap", "--table-s3")   # --x-s3 ends a directory bucket's name


def region_problem(region: Any) -> str | None:
    """Plain words for a region name AWS has no region of (with the near one when it is a typo), else None."""
    if apart := PARTITIONS.region_refusal(region):       # AWS China, GovCloud and the like: said as that
        return repr(region) + apart.removeprefix(region)   # in quotes, as below: the settings file's line is found by it
    if not isinstance(region, str) or not REGION_RE.fullmatch(region):
        shown = region if isinstance(region, str) else str(region)
        near = ""
        if isinstance(region, str) and REGION_RE.fullmatch(region.strip().lower().replace("_", "-")):
            near = f"; did you mean {region.strip().lower().replace('_', '-')}?"
        return f"{shown!r} is not the name of a standard AWS region, like us-east-1{near}"
    word = region.split("-")[1]
    if word not in REGION_WORDS:
        ratio = {w: difflib.SequenceMatcher(None, word, w).ratio() for w in REGION_WORDS}
        best = max(ratio.values())
        close = [region.replace(word, w, 1) for w in REGION_WORDS if ratio[w] == best and best >= 0.6]
        near = f"; did you mean {' or '.join(close)}?" if close else ""
        return f"{region!r} is not an AWS region name (no region is called {word!r}){near}"
    return None


def bucket_name_problem(name: Any, old: bool = False) -> str | None:
    """Plain words for why name cannot be a bucket's (S3's naming rules), else None. old: also take the names
    S3 allowed in us-east-1 until 2018 (capitals, underscores, up to 255 characters): such buckets still exist."""
    if not isinstance(name, str):
        return f"{name!r} is not a bucket name (it must be text)"
    if old and re.fullmatch(r"[A-Za-z0-9._-]{3,255}", name) and not name.endswith(BUCKET_RESERVED_ENDS):
        return None
    if not 3 <= len(name) <= 63:
        return f"{name!r} is not a bucket name: S3 names are 3 to 63 characters"
    if not re.fullmatch(r"[a-z0-9.-]+", name):
        return f"{name!r} is not a bucket name: S3 names use only lowercase letters, digits, dots and hyphens"
    if not (name[0].isalnum() and name[-1].isalnum()):
        return f"{name!r} is not a bucket name: S3 names start and end with a letter or digit"
    if any(p in name for p in ("..", ".-", "-.")):
        return f"{name!r} is not a bucket name: S3 names never hold two dots, or a dot beside a hyphen"
    if re.fullmatch(r"[0-9]+(\.[0-9]+){3}", name):
        return f"{name!r} is not a bucket name: S3 names never look like an IP address"
    if name.endswith(BUCKET_RESERVED_ENDS):
        return f"{name!r} is not a bucket name: S3 keeps names ending like that for itself"
    return None


PATH_KEYS = ("state_dir", "token_file", "tag_rules_file", "naming_file")


def path_problem(path: str, own_home: bool = False) -> str | None:
    """Plain words for why path cannot be a file's or folder's on this machine, else None. own_home: also when it
    is in the person's own home folder and this machine does not say where that is (a container with no HOME;
    only a path about to be used is refused for that)."""
    if chr(0) in path:
        return "holds a NUL character, which no path can"
    try:
        full = Path(path).expanduser()
        sizes = [len(os.fsencode(part)) for part in full.parts]
    except RuntimeError:
        if path.split("/")[0] != "~":
            return f"names a home folder this machine does not have: {path!r}"
        return "is in your home folder, and this machine does not say where that is (set HOME)" if own_home else None
    except UnicodeEncodeError:
        return "holds characters this machine cannot use in a path"
    if any(size > 255 for size in sizes) or sum(sizes) + len(sizes) > 4095:
        return "is too long to be a path"
    return None


def validate(s: Settings) -> None:
    """Refuse settings that cannot work, with the setting's name and what it takes (SettingsError)."""
    names = set(re.findall(r"{([a-z_]+)}", s.name_pattern))
    if not names <= NAME_FIELDS:
        raise SettingsError(f"name_pattern may use only {sorted(NAME_FIELDS)}")
    if not names & {"scope", "project", "owner"}:
        raise SettingsError("name_pattern must contain {scope} (or {project} or {owner})")
    if not names & {"code", "account"}:
        raise SettingsError("name_pattern must contain {code} or {account}, so names stay apart")
    literal = re.sub(r"{[a-z_]+}", "", s.name_pattern)
    if not re.fullmatch(r"[a-z0-9-]*", literal):
        raise SettingsError("name_pattern may hold only lowercase letters, digits and hyphens outside the {fields}")
    if problem := pattern_hyphen_problem(s.name_pattern):
        raise SettingsError(f"name_pattern {problem}")
    if not s.regions or s.regions[0] == ANY_REGION:
        raise SettingsError("regions must name at least one region first (the default); \"*\" may follow it")
    for name, listed in (("regions", [r for r in s.regions if r != ANY_REGION]), ("kms_keys", s.kms_keys),
                         ("access_log_buckets", s.access_log_buckets)):
        for region in listed:
            if problem := region_problem(region):
                raise SettingsError(f"{name}: {problem}")
    # An ARN of AWS China, GovCloud and the like is said as that, not as a mistyped ARN (partitions.py).
    for name, arns in (("role_arn", (s.role_arn,)), ("role_trusted", s.role_trusted), ("org_role_arn", (s.org_role_arn,)),
                       ("org_trusted", s.org_trusted), ("kms_keys", tuple(s.kms_keys.values())),
                       ("backup_role_arn", (s.backup_role_arn,)), ("replication_role_arn", (s.replication_role_arn,))):
        for arn in arns:
            if apart := PARTITIONS.arn_refusal(arn):
                raise SettingsError(f"{name}: {apart}")
    for name in ("environments", "sensitivities"):
        if not getattr(s, name):
            raise SettingsError(f"{name} must not be empty")
        for value in getattr(s, name):
            if not SLUG_RE.fullmatch(value):
                raise SettingsError(f"{name}: {value!r}: choices use lowercase letters, digits and single hyphens")
    if not set(s.kms_sensitivities) <= set(s.sensitivities):
        raise SettingsError("kms_sensitivities must be a subset of sensitivities")
    if not 1 <= s.min_retention_days <= s.max_retention_days:
        raise SettingsError("retention days: 1 <= min_retention_days <= max_retention_days")
    if s.max_retention_days > MAX_RETENTION_DAYS:
        raise SettingsError(f"max_retention_days must be at most {MAX_RETENTION_DAYS} (100 years)")
    for name in ("environments", "sensitivities"):
        if len(set(getattr(s, name))) != len(getattr(s, name)):
            raise SettingsError(f"{name} must list each choice once")
    for name, days in s.retention_presets.items():
        if not SLUG_RE.fullmatch(name) or isinstance(days, bool) or not isinstance(days, int):
            raise SettingsError(f"retention_presets: {name!r} must be a lowercase name with a whole number of days")
        if name == NEVER_WORD:
            raise SettingsError("retention_presets: 'never' has its own meaning (files are not deleted); pick another name")
        if not s.min_retention_days <= days <= s.max_retention_days:
            raise SettingsError(f"retention_presets: {name!r} is outside the allowed range (min_retention_days "
                                f"{s.min_retention_days} to max_retention_days {s.max_retention_days})")
    for days in (s.old_version_days, s.unfinished_upload_days):
        if not 1 <= days <= 3650:
            raise SettingsError("old_version_days and unfinished_upload_days must be 1 to 3650")
    if any(not isinstance(a, str) or not re.fullmatch(r"[0-9]{12}", a) for a in s.event_accounts):
        raise SettingsError("event_accounts must contain twelve-digit strings")
    for label, number in s.org_accounts.items():
        if (not isinstance(label, str) or not SLUG_RE.fullmatch(label)
                or not isinstance(number, str) or not re.fullmatch(r"[0-9]{12}", number)):
            raise SettingsError("org_accounts maps lowercase slugs to twelve-digit strings")
    if len(set(s.org_accounts.values())) != len(s.org_accounts):
        raise SettingsError("org_accounts must list each account only once")
    if s.org_accounts_from not in ("settings", "organizations"):
        raise SettingsError('org_accounts_from must be "settings" or "organizations"')
    if s.org_role_arn and not re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[\w+=,.@/-]{1,128}", s.org_role_arn):
        raise SettingsError("org_role_arn must be an IAM role ARN (arn:aws:iam::ACCOUNT:role/NAME) or empty")
    if isinstance(s.org_refresh_hours, bool) or not 1 <= s.org_refresh_hours <= 168:
        raise SettingsError("org_refresh_hours must be 1 to 168 (a week)")
    if not re.fullmatch(r"[\w+=,.@-]{1,64}", s.org_role_name):
        raise SettingsError("org_role_name must be an IAM role name (letters, digits and + = , . @ _ -, at most 64)")
    if any(not isinstance(a, str) or not re.fullmatch(r"arn:aws:(iam|sts)::[0-9]{12}:[\w+=,.@/:-]+", a)
           for a in s.org_trusted):
        raise SettingsError("org_trusted must contain IAM ARNs (arn:aws:iam::ACCOUNT:role/NAME)")
    if any(not isinstance(a, str) or not re.fullmatch(r"[0-9]{12}", a) for a in s.grant_accounts):
        raise SettingsError("grant_accounts must contain twelve-digit account numbers as strings")
    for arn in s.kms_keys.values():
        if not isinstance(arn, str) or not re.fullmatch(r"arn:aws:kms:[a-z0-9-]+:[0-9]{12}:(?:key/[A-Za-z0-9_-]+|alias/[A-Za-z0-9/_-]{1,250})", arn):
            raise SettingsError("kms_keys values must be KMS key or alias ARNs (arn:aws:kms:REGION:ACCOUNT:key/ID)")
    for region, arn in s.kms_keys.items():
        if ":alias/aws/" in arn:
            raise SettingsError("kms_keys needs a customer-managed key. Replace the AWS-managed alias for " + region)
        if arn.split(":")[3] != region:
            raise SettingsError(f"kms_keys: the key for {region} is in another region ({arn.split(':')[3]}); "
                                "a KMS key works only in its own region")
    for region, bucket in s.access_log_buckets.items():
        if problem := bucket_name_problem(bucket):
            raise SettingsError(f"access_log_buckets: the bucket for {region} {problem}")
    from .transitions import NONE_WORDS as _none, parse_chain
    for name, value in s.transition_presets.items():
        if not SLUG_RE.fullmatch(name) or name in _none or name == "custom" or not isinstance(value, str):
            raise SettingsError(f"transition_presets: {name!r} needs a lowercase name and CLASS:DAYS[+CLASS:DAYS]")
        try:
            parse_chain(value)
        except ValueError as exc:
            raise SettingsError(f"transition_presets: {name}: {exc}") from exc
    for name, specs in s.layouts.items():
        if not SLUG_RE.fullmatch(name) or not isinstance(specs, list) or not specs:
            raise SettingsError(f"layouts: {name!r} must be a lowercase name with a list of folders")
        for spec in specs:
            if not isinstance(spec, str) or not FOLDER_SPEC_RE.fullmatch(spec):
                raise SettingsError(f"layouts: {name!r}: {spec!r} is not a folder like landing or landing=30")
    if not s.managed_by or not re.fullmatch(r"[A-Za-z0-9 _.:/=+@-]{1,256}", s.managed_by):
        raise SettingsError("managed_by must be a short tag value")
    for name in ("extra_tags", "cost_tags", "required_tags", "tag_suggestions"):
        for key in getattr(s, name):
            if isinstance(key, str) and key.strip().lower().startswith("aws:"):
                raise SettingsError(f"{name}: {key!r}: keys starting with aws: are kept by AWS; pick another key")
            if isinstance(key, str) and tag_length(key) > TAG_KEY_MAX:
                raise SettingsError(f"{name}: {key!r}: a key is at most {TAG_KEY_MAX} characters and this one has "
                                    f"{tag_length(key)}")
    for key, value in s.extra_tags.items():
        if (not isinstance(key, str) or not TAG_KEY_RE.fullmatch(key) or tag_length(key) > TAG_KEY_MAX
                or key.lower().startswith("aws:") or not isinstance(value, str)):
            raise SettingsError(f"extra_tags: {key!r} is not a valid tag")
        if key in RESERVED_TAG_KEYS or key.startswith("TwGrant"):
            raise SettingsError(f"extra_tags: {key!r} is set by the tool itself")
        value = tag_composed(value)
        if tag_length(value) > TAG_VALUE_MAX:
            raise SettingsError(f"extra_tags: {key!r}: a value is at most {TAG_VALUE_MAX} characters and this one has "
                                f"{tag_length(value)}")
        if not TAG_VALUE_RE.fullmatch(value):
            raise SettingsError(f"extra_tags: {key!r}: the value must be at most 256 letters, digits, spaces and "
                                ". : / = + - @ _")
    if not SLUG_RE.fullmatch(s.plugin_id):
        raise SettingsError("plugin_id uses lowercase letters, digits and single hyphens")
    if not s.menu_label.strip() or len(s.menu_label) > 24 or not plain_text(s.menu_label):
        raise SettingsError("menu_label must be 1 to 24 characters, on one line")
    if not s.serve_host.strip() or any(c.isspace() for c in s.serve_host):
        raise SettingsError("serve_host must be a host name or address, like 127.0.0.1")
    for name in ("state_dir", "token_file"):
        if not getattr(s, name).strip():
            raise SettingsError(f"{name} must name a path")
    for name in PATH_KEYS:
        if problem := path_problem(getattr(s, name)):
            raise SettingsError(f"{name} {problem}")
    if not 1 <= s.serve_port <= 65535:
        raise SettingsError("serve_port must be 1 to 65535")
    if s.serve_url and not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", s.serve_url):
        raise SettingsError("serve_url must be an http:// or https:// address")
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", s.check_time):
        raise SettingsError("check_time must be a time like 02:30")
    if not 1 <= s.stats_refresh_hours <= 24 * 7:
        raise SettingsError("stats_refresh_hours must be 1 to 168")
    if not 0 <= s.request_metrics_cents_per_month <= 100_000:
        raise SettingsError("request_metrics_cents_per_month must be 0 to 100000")
    if not 1 <= s.stale_check_hours <= 24 * 30:
        raise SettingsError("stale_check_hours must be 1 to 720")
    if s.endpoint_url:
        from tidewater_toolkit.s3compat.addresses import EndpointRefused, check_endpoint
        try:
            check_endpoint(s.endpoint_url)
        except EndpointRefused as e:
            raise SettingsError(f"endpoint_url: {e}") from e
    if s.role_arn and not re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]{1,512}", s.role_arn):
        raise SettingsError("role_arn must be an IAM role ARN, like arn:aws:iam::ACCOUNT:role/tidewater-buckets")
    if s.account_id and not re.fullmatch(r"[0-9]{12}", s.account_id):
        raise SettingsError('account_id must be a twelve-digit account number in quotes, like "111122223333"')
    if s.account_id and s.role_arn and s.role_arn.split(":")[4] != s.account_id:
        raise SettingsError("role_arn is a role in another account than account_id")
    if not re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,64}", s.role_name):
        raise SettingsError("role_name must be an IAM role name (letters, digits and +=,.@_-, at most 64)")
    for arn in s.role_trusted:
        if not re.fullmatch(r"arn:aws:(iam|sts)::[0-9]{12}:[A-Za-z0-9+=,.@_/:-]{1,512}", arn):
            raise SettingsError(f"role_trusted: {arn!r} is not an IAM ARN")
    if not re.fullmatch(r"alias/[A-Za-z0-9/_-]{1,250}", s.kms_alias) or s.kms_alias.startswith("alias/aws/"):
        raise SettingsError("kms_alias must look like alias/tidewater-buckets (and not start with alias/aws/)")
    if not {"account", "region"} <= set(re.findall(r"{([a-z_]+)}", s.log_bucket_pattern)) or \
            not re.fullmatch(r"[a-z0-9-]*", re.sub(r"{(account|region)}", "", s.log_bucket_pattern)):
        raise SettingsError("log_bucket_pattern must hold {account} and {region}, and otherwise only a-z, 0-9 and hyphens")
    if not 1 <= s.log_retention_days <= 3650:
        raise SettingsError("log_retention_days must be 1 to 3650")
    if not re.fullmatch(r"console\.(aws\.amazon\.com|amazonaws-us-gov\.com|amazonaws\.cn)", s.aws_console_domain):
        raise SettingsError("aws_console_domain must be console.aws.amazon.com, console.amazonaws-us-gov.com or "
                            "console.amazonaws.cn")
    if s.console_url and not re.fullmatch(r"https?://[^\s/]+/?", s.console_url):
        raise SettingsError("console_url must be an http:// or https:// address, like http://127.0.0.1:21090")
    if not re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,64}", s.backup_role_name):
        raise SettingsError("backup_role_name must be an IAM role name (letters, digits and +=,.@_-, at most 64)")
    if s.backup_role_arn and not re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]{1,512}", s.backup_role_arn):
        raise SettingsError("backup_role_arn must be an IAM role ARN, like arn:aws:iam::ACCOUNT:role/tidewater-buckets-backup")
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,50}", s.backup_vault):
        raise SettingsError("backup_vault must be 2 to 50 letters, digits, hyphens or underscores")
    if isinstance(s.backup_cents_per_gb_month, bool) or not 0 <= s.backup_cents_per_gb_month <= 10_000:
        raise SettingsError("backup_cents_per_gb_month must be 0 to 10000")
    for key in s.cost_tags:
        if (not isinstance(key, str) or not TAG_KEY_RE.fullmatch(key) or tag_length(key) > TAG_KEY_MAX
                or key.lower().startswith("aws:")):
            raise SettingsError(f"cost_tags: {key!r} is not a tag key of your own")
    if len(s.cost_tags) > 20:
        raise SettingsError("cost_tags may name at most 20 tag keys")
    for name in ("required_tags", "tag_suggestions"):
        keys = getattr(s, name)
        if len(keys) > 20:
            raise SettingsError(f"{name} may name at most 20 tag keys")
        for key in keys:
            if (not isinstance(key, str) or not TAG_KEY_RE.fullmatch(key) or tag_length(key) > TAG_KEY_MAX
                    or key.lower().startswith("aws:")):
                raise SettingsError(f"{name}: {key!r} is not a tag key (1 to 128 letters, digits, spaces, + - = . _ : / @)")
    if isinstance(s.tip_min_saving_cents, bool) or not 0 <= s.tip_min_saving_cents <= 1_000_000:
        raise SettingsError("tip_min_saving_cents must be 0 to 1000000")
    if isinstance(s.monthly_budget_dollars, bool) or not 0 <= s.monthly_budget_dollars <= 10_000_000:
        raise SettingsError("monthly_budget_dollars must be 0 to 10000000")
    if isinstance(s.tip_growth_percent, bool) or not 1 <= s.tip_growth_percent <= 1000:
        raise SettingsError("tip_growth_percent must be 1 to 1000")
    for bucket in s.size_limits:
        if problem := bucket_name_problem(bucket, old=True):
            raise SettingsError(f"size_limits: {problem}")
    for key, gb in {"size_limit_gb": s.size_limit_gb, **{f"size_limits.{k}": v for k, v in s.size_limits.items()}}.items():
        floor = 0 if key == "size_limit_gb" else 1
        if isinstance(gb, bool) or not isinstance(gb, int) or not floor <= gb <= 10_000_000:
            raise SettingsError(f"{key} must be whole GB, {floor} to 10000000")
    if isinstance(s.size_warn_percent, bool) or not isinstance(s.size_warn_percent, int) or \
            not 1 <= s.size_warn_percent <= 100:
        raise SettingsError("size_warn_percent must be 1 to 100")
    if isinstance(s.cors_max_age_seconds, bool) or not 0 <= s.cors_max_age_seconds <= 86_400:
        raise SettingsError("cors_max_age_seconds must be 0 to 86400")
    if not isinstance(s.access_point_pattern, str) or "{point}" not in s.access_point_pattern or \
            set(re.findall(r"{([^}]*)}", s.access_point_pattern)) - {"point", "project", "owner", "environment", "bucket"} or \
            not re.fullmatch(r"([a-z0-9-]|{point}|{project}|{owner}|{environment}|{bucket})+", s.access_point_pattern):
        raise SettingsError("access_point_pattern must use {point}, may use {project}, {owner}, {environment} and {bucket}, "
                            "and otherwise only lower case letters, digits and hyphens")
    if isinstance(s.forgotten_after_days, bool) or not isinstance(s.forgotten_after_days, int) or \
            not 7 <= s.forgotten_after_days <= 3650:
        raise SettingsError("forgotten_after_days must be 7 to 3650")
    _check_exposure_weights(s.exposure_weights)
    from .network import check_default
    try:
        check_default(s.network_default, tuple(s.sensitivities))
    except ValueError as e:
        raise SettingsError(str(e)) from None
    if isinstance(s.share_link_max_hours, bool) or not isinstance(s.share_link_max_hours, int) or \
            not 1 <= s.share_link_max_hours <= 168:
        raise SettingsError("share_link_max_hours must be 1 to 168 (S3's own limit for a share link is 7 days)")
    if not isinstance(s.scan_deny_threats, bool):
        raise SettingsError("scan_deny_threats must be true or false")
    for bucket in s.scan_buckets:
        if problem := bucket_name_problem(bucket):
            raise SettingsError(f"scan_buckets must list exact bucket names: {problem}")
    for key in ("scan_cents_per_gb", "express_cents_per_hundred_gb"):
        value = getattr(s, key)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100_000:
            raise SettingsError(f"{key} must be 0 to 100000 (whole cents)")
    for key in ("tables_unreferenced_days", "tables_noncurrent_days"):
        value = getattr(s, key)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 3650:
            raise SettingsError(f"{key} must be 1 to 3650 (days)")
    if s.tables_storage_class not in ("standard", "intelligent-tiering"):
        raise SettingsError("tables_storage_class must be standard or intelligent-tiering")
    value = s.tables_cents_per_hundred_gb_month
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100_000:
        raise SettingsError("tables_cents_per_hundred_gb_month must be 0 to 100000 (whole cents)")
    if isinstance(s.tiering_archive_days, bool) or not isinstance(s.tiering_archive_days, int) or \
            not 90 <= s.tiering_archive_days <= 730:
        raise SettingsError("tiering_archive_days must be 90 to 730")
    if isinstance(s.tiering_deep_days, bool) or not isinstance(s.tiering_deep_days, int) or \
            not max(180, s.tiering_archive_days + 1) <= s.tiering_deep_days <= 730:
        raise SettingsError("tiering_deep_days must be 180 to 730, and more than tiering_archive_days")
    if not isinstance(s.storage_lens_prefix, str) or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", s.storage_lens_prefix):
        raise SettingsError("storage_lens_prefix must be one folder name: a-z, 0-9 and hyphens")
    if s.storage_lens_prefix == s.inventory_prefix:
        raise SettingsError("storage_lens_prefix and inventory_prefix must differ")
    if not isinstance(s.inventory_prefix, str) or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", s.inventory_prefix):
        raise SettingsError("inventory_prefix must be one folder name: a-z, 0-9 and hyphens")
    if any(not isinstance(a, str) or not re.fullmatch(r"[0-9]{12}", a) for a in s.replication_accounts):
        raise SettingsError("replication_accounts must contain twelve-digit strings")
    if isinstance(s.replication_transfer_cents_per_gb, bool) or not 0 <= s.replication_transfer_cents_per_gb <= 100:
        raise SettingsError("replication_transfer_cents_per_gb must be 0 to 100")
    for table in ("owner_people", "owner_groups"):
        for slug, name in getattr(s, table).items():
            if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or not 2 <= len(slug) <= 20:
                raise SettingsError(f"{table}: {slug!r} must be an owner slug (2 to 20 lowercase letters, digits, hyphens)")
            if not isinstance(name, str) or len(name) > 80 or "<" in name or ">" in name or not plain_text(name):
                raise SettingsError(f"{table}: the name for {slug} must be plain text, at most 80 characters")
    if set(s.owner_people) & set(s.owner_groups):
        raise SettingsError("owner_people and owner_groups must not share a slug")
    if len(s.owner_people) + len(s.owner_groups) > 1000:
        raise SettingsError("owner_people and owner_groups may name at most 1000 owners together")
    if not isinstance(s.group_roles, dict) or len(s.group_roles) > 500:
        raise SettingsError("group_roles must map at most 500 groups to role names")
    seen_roles: dict[str, str] = {}
    for slug, role in s.group_roles.items():
        if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug) or len(slug) > 40:
            raise SettingsError(f"group_roles: {slug!r} must be a group's short name from the Owner list")
        if not isinstance(role, str) or not re.fullmatch(r"[A-Za-z0-9_+=.@-]{1,64}", role):
            raise SettingsError(f"group_roles: the role for {slug} must be an IAM role name (letters, digits and "
                                "+ = . @ _ -, at most 64)")
        if role in seen_roles:
            raise SettingsError(f"group_roles: {seen_roles[role]} and {slug} both use role {role}. AWS could not "
                                "tell the two groups apart, so give each group its own role")
        seen_roles[role] = slug
    if s.owner_directory not in ("", "identity-center"):
        raise SettingsError('owner_directory must be "" (off) or "identity-center"')
    if s.identity_store_id and not re.fullmatch(r"d-[0-9a-f]{10}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                                                s.identity_store_id):
        raise SettingsError("identity_store_id must be an Identity Center store ID, like d-1234567890")
    if s.identity_center_region and (problem := region_problem(s.identity_center_region)):
        raise SettingsError(f"identity_center_region: {problem}")
    if isinstance(s.directory_refresh_hours, bool) or not isinstance(s.directory_refresh_hours, int) or \
            not 1 <= s.directory_refresh_hours <= 24 * 7:
        raise SettingsError("directory_refresh_hours must be 1 to 168")
    if s.console_start and not all(isinstance(a, str) and a for a in s.console_start):
        raise SettingsError("console_start must be a command as a list of words")
    if s.default_environment and s.default_environment not in s.environments:
        raise SettingsError("default_environment must be one of the environments (or empty)")
    if s.default_sensitivity and s.default_sensitivity not in s.sensitivities:
        raise SettingsError("default_sensitivity must be one of the sensitivities (or empty)")
    if s.default_retention == NEVER_WORD:
        if not s.never_delete:
            raise SettingsError("default_retention is never, but never_delete is off; name a preset or a number of days")
    elif s.default_retention and s.default_retention not in s.retention_presets:
        days = s.default_retention
        if not re.fullmatch(r"[0-9]{1,6}", days) or not s.min_retention_days <= int(days) <= s.max_retention_days:
            raise SettingsError(f"default_retention must be never, a retention preset or a number of days "
                                f"({s.min_retention_days} to {s.max_retention_days})")
    from .transitions import NONE_WORDS, parse_chain, preset
    if s.default_storage not in NONE_WORDS:
        try:
            parse_chain(preset(s.default_storage, s.transition_presets))
        except ValueError as exc:
            raise SettingsError(f"default_storage must be standard, smart, a transition preset or CLASS:DAYS ({exc})") from exc



def _check_exposure_weights(given: Any) -> None:
    from .exposure import CHECKS, DEFAULT_WEIGHTS
    if not isinstance(given, dict):
        raise SettingsError("exposure_weights must be a table: " + ", ".join(f"{k} = N" for k in CHECKS))
    for key, v in given.items():
        if key not in CHECKS:
            raise SettingsError(f"exposure_weights: {key!r} is not a check; the checks are " + ", ".join(CHECKS))
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 100:
            raise SettingsError(f"exposure_weights.{key} must be a whole number 0 to 100")
    if sum({**DEFAULT_WEIGHTS, **given}.values()) <= 0:
        raise SettingsError("exposure_weights: at least one check must weigh more than 0")

RESERVED_TAG_KEYS = ("ManagedBy", "Owner", "Purpose", "Scope", "Description", "Environment", "DataSensitivity", "RetentionDays", "Folders", "TwTransitions", "TwObjectLock",
                     "TwEmptying", "TwOldVersionDays", "TwUploadDays", "TwAccessPoints", "TwNetwork", "TwScan", "TwScanDeny", "TwAsFound")
# On a bucket managed with only its tags: the day it was chosen (as_found.py).
AS_FOUND_TAG = "TwAsFound"


# Settings changed in the console (Settings > S3, console_settings.py) are kept in the state folder, in their own
# file, so the hand-written settings file (and its comments) is never rewritten. Only these keys are read from it.
CONSOLE_FILE = "console-settings.toml"
CONSOLE_KEYS = frozenset({
    "owner_directory", "directory_refresh_hours", "group_grants", "group_roles", "owners_from_buckets", "owner_people", "owner_groups",
    "regions", "name_pattern", "reserved_names", "account_regional_names",
    "default_environment", "default_sensitivity", "default_retention", "default_storage", "environments", "sensitivities",
    "kms_sensitivities", "kms_everywhere",
    "required_tags", "tag_suggestions", "extra_tags", "cost_tags",
    "never_delete", "retention_presets", "min_retention_days", "max_retention_days", "old_version_days", "unfinished_upload_days",
    "layouts", "check_time", "stale_check_hours", "home_lead", "menu_label",
    "request_metrics_offer", "request_metrics_cents_per_month", "stats_refresh_hours", "size_limit_gb",
    "size_warn_percent", "tip_min_saving_cents", "monthly_budget_dollars",
    "scan_deny_threats"})      # the last is on no settings page: the plan that blocks marked files saves it (marked_files.py)


def _environ(environ: dict[str, str] | None) -> dict[str, str]:
    return dict(os.environ if environ is None else environ)


def env_keys(environ: dict[str, str] | None = None) -> set[str]:
    """The settings this machine's TW_S3_* variables set; they win over every file."""
    return set(_from_env(_environ(environ)))


def _from_env(env: dict[str, str]) -> dict[str, Any]:
    """The kit's reading of the TW_S3_* variables; a value it cannot read is a SettingsError naming the variable.
    JSON nested past the tool's own limit is refused here first, in the kit's words: the kit leaves the limit to Python,
    and 3.14 hardly has one."""
    for name, kind in kit.kinds(Settings).items():
        var = ENV_PREFIX + name.upper()
        if kind == "table" and too_deep(env.get(var, "")):
            raise SettingsError(f'{var} must be a JSON object, like {{"name": "value"}} (it is nested too deeply)')
    return kit.from_env(Settings, ENV_PREFIX, env)


UTF8_BOM = b"\xef\xbb\xbf"
WIDE_BOMS = (b"\xff\xfe", b"\xfe\xff")    # UTF-16 and UTF-32, either byte order (UTF-32 LE starts like UTF-16 LE)
# Characters that break a line or turn text around without showing: line and paragraph separators and the
# bidirectional embeddings, overrides and isolates (a label reading backwards on the page).
BIDI_CONTROLS = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200E, 0x200F, 0x061C))


def plain_text(text: str) -> bool:
    """True when text shows as it reads, on one line: no control characters, line or paragraph separators,
    bidirectional controls or lone surrogates (bytes not UTF-8 in a TW_S3_* variable come in as those)."""
    return not any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in BIDI_CONTROLS for c in text)


def console_path(state_dir: str) -> Path:
    """Where the settings changed in the console are kept: a file of their own in the state folder."""
    return Path(state_dir).expanduser() / CONSOLE_FILE


# Python neither reads nor shows a whole number of more digits than this (ValueError, not a TOML error; a longer one
# in hexadecimal is read, then fails when an error shows it). No setting takes one anywhere near it.
MAX_DIGITS = 4300
_LONG_NUMBER = re.compile(r"[0-9](?:_?[0-9]){%d,}" % MAX_DIGITS)
_TOO_LONG = 10 ** MAX_DIGITS


def _holds_long_number(value: Any) -> bool:
    stack = [value]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
        elif isinstance(v, int) and abs(v) >= _TOO_LONG:
            return True
    return False


def _parse_toml(text: str) -> dict[str, Any]:
    """tomllib.loads, with a whole number too long for Python as a SettingsError naming its setting."""
    cut = False
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise
    except ValueError:      # read again with each such number in hexadecimal, only to find whose it is
        cut = True
        data = tomllib.loads(_LONG_NUMBER.sub(hex(_TOO_LONG), text))
    known = {f.name for f in fields(Settings)}
    for key, value in data.items():
        grouped = isinstance(value, dict) and key not in known
        for name, inner in (value.items() if grouped else [(key, value)]):
            if _holds_long_number(inner):
                e = SettingsError(f"{name if name in known else repr(name)} holds a whole number of more than "
                                  f"{MAX_DIGITS} digits")
                e.setting, e.group = name, key if grouped else None   # type: ignore[attr-defined]
                raise e
    if cut:
        raise SettingsError(f"settings file holds a whole number of more than {MAX_DIGITS} digits")
    return data


def read_toml(path: str | os.PathLike[str], raw: bytes | None = None,
              seen: Callable[[bytes], None] | None = None) -> dict[str, Any]:
    """A settings file's table. A UTF-8 byte-order mark and Windows or old Mac line ends are read as plain UTF-8.
    A file that is missing, not TOML, nested too deeply, not UTF-8 (UTF-16 and UTF-32 named as such), a folder or
    unreadable is a SettingsError naming it (the kit's reader covers the first two only).
    raw: read this in place of the file (last_good.py). seen: told what was read from the file."""
    p = Path(path).expanduser()
    try:
        if raw is None:
            raw = p.read_bytes()
            if seen:
                seen(raw)
        if raw.startswith(UTF8_BOM):       # Windows Notepad's "UTF-8 with BOM": the text is UTF-8 all the same
            raw = raw[len(UTF8_BOM):]
        if raw.startswith(WIDE_BOMS) or raw.count(b"\x00") * 4 > len(raw):   # UTF-16 text: every other byte
            raise SettingsError(f"settings file is not UTF-8 text: {p} (it looks like UTF-16 or UTF-32; "
                                "save it as UTF-8)")
        # Line ends as Python's text reading took them before: Windows (CRLF) and old Mac (CR) both read as LF.
        data = _parse_toml(raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"))
        if doc_too_deep(data):         # tomllib gives up much deeper, and not at the same depth on every Python
            raise SettingsError(f"settings file is not valid TOML: lists or tables nested too deeply: {p}")
        return data
    except FileNotFoundError as e:
        raise SettingsError(f"settings file not found: {p}") from e
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"settings file is not valid TOML: {e}") from e
    except RecursionError as e:
        raise SettingsError(f"settings file is not valid TOML: lists or tables nested too deeply: {p}") from e
    except UnicodeDecodeError as e:
        raise SettingsError(f"settings file is not UTF-8 text: {p}") from e
    except IsADirectoryError as e:
        raise SettingsError(f"settings file is a folder, not a file: {p}") from e
    except OSError as e:
        if kit.closed_to_you(p):
            raise AdminOnly from None
        raise SettingsError(f"settings file cannot be read: {p} ({e.strerror or type(e).__name__})") from e


_HEADER = re.compile(r"^\[\[?\s*(.+?)\s*\]\]?\s*(#.*)?$")
_ASSIGN = re.compile(r"""^((?:"[^"]*"|'[^']*'|[A-Za-z0-9_-]+)(?:\s*\.\s*(?:"[^"]*"|'[^']*'|[A-Za-z0-9_-]+))*)\s*=""")


def _path(text: str) -> list[str]:
    """A TOML key path (a.b, "a".'b') as its parts."""
    return [p.strip().strip("\"'") for p in re.findall(r"""("[^"]*"|'[^']*'|[^.]+)""", text)]


def _holds(line: str, value: str) -> bool:
    """True when the line has value as a whole ("us-east" is not in "us-east-1")."""
    return bool(re.search(rf"(?<![\w.-]){re.escape(value)}(?![\w.-])", line))


def setting_line(text: str, key: str, value: str | None = None, group: str | None = None) -> int | None:
    """The 1-based line of a settings file's text that sets key (as key = ..., [key], [group] key = ... or
    key.entry = ...); with value, the line within that setting holding it (an entry of a list or table written
    over several lines). None when no line sets it."""
    lines = text.split("\n")
    table: list[str] = []
    start = None
    for i, line in enumerate(lines):
        s = line.strip()
        if start is not None:                       # inside the setting: until the next table or setting
            m = _HEADER.match(s) if s.startswith("[") else None
            a = _ASSIGN.match(s)
            if m or (a and key not in table + _path(a.group(1))):
                break
            if value is not None and _holds(line, value):
                return i + 1
            continue
        if s.startswith("[") and (m := _HEADER.match(s)):
            table = _path(m.group(1))
            if key in table and (group is None or group in table):
                start = i + 1
                if value is None or _holds(line, value):
                    return start
            continue
        if (a := _ASSIGN.match(s)) and key in (parts := table + _path(a.group(1))) and (group is None or group in parts):
            start = i + 1
            if value is None or _holds(line, value):
                return start
    return start


def _set_keys(data: dict[str, Any]) -> set[str]:
    """The settings a file's table sets, flat or inside group tables."""
    known = {f.name for f in fields(Settings)}
    out = set()
    for key, value in data.items():
        if key in known:
            out.add(key)
        elif isinstance(value, dict):
            out.update(k for k in value if k in known)
    return out


def _named(message: str, error: Exception) -> list[str]:
    """The settings an error is about, the one at fault first: the one it carries, else each named in its words."""
    given = getattr(error, "setting", None)
    known = {f.name for f in fields(Settings)}
    found = sorted({m.start(): m.group(0) for m in re.finditer(r"[a-z][a-z0-9_]*", message)
                    if m.group(0) in known}.items())
    names = [name for _, name in found]
    return ([given] if given is not None else []) + [n for n in dict.fromkeys(names) if n != given]


def where_in_file(error: SettingsError, path: Path, sets: set[str] | None = None) -> SettingsError:
    """error with the file and the line that set its setting in front ("PATH, line N: ..."); unchanged when the
    file sets none of the settings it names."""
    message = str(error)
    try:
        text = path.read_bytes().decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    except OSError:
        # The file cannot be read again: the error stays as it is, without a line number.
        return error
    for key in _named(message, error):
        if sets is not None and key not in sets and key != getattr(error, "setting", None):
            continue
        quoted = [q for q in re.findall(r"'([^']*)'", (message.partition(key)[2] if key else "") or message) if q]
        line = None
        for value in quoted:
            line = setting_line(text, key, value, getattr(error, "group", None))
            if line is not None:
                break
        line = line or setting_line(text, key, group=getattr(error, "group", None))
        if line is not None:
            out = SettingsError(f"{path}, line {line}: {message}")
            out.setting = key          # type: ignore[attr-defined]
            return out
    return error


_HALVES = re.compile(r"(\\\\)|\\u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})")


def _mended(text: str) -> str:
    """text with each character earlier versions wrote as two escaped halves (as JSON does, and TOML does not take) as
    itself: one emoji in an owner's name made the whole console file unreadable."""
    def whole(m: re.Match[str]) -> str:
        if m.group(1):
            return m.group(1)
        return chr(0x10000 + ((int(m.group(2), 16) - 0xD800) << 10) + int(m.group(3), 16) - 0xDC00)
    return _HALVES.sub(whole, text)


def _read_console(p: Path, raw: bytes | None = None,
                  seen: Callable[[bytes], None] | None = None) -> tuple[dict[str, Any], bool]:
    """Everything in the console's file, and whether an earlier version wrote it in a way that had to be mended."""
    try:
        return read_toml(p, raw, seen), False
    except SettingsError as e:
        try:
            text = (p.read_bytes() if raw is None else raw).decode("utf-8")
            if (mended := _mended(text)) != text and not doc_too_deep(data := _parse_toml(mended)):
                return data, True
        except (OSError, ValueError, RecursionError, SettingsError):
            # Not mendable either: the first error is raised just below.
            pass
        raise e


def backup_file(path: Path) -> Path:
    """Copy path, byte for byte and with its owner and permissions, to a new name beside it; an earlier copy is never
    written over."""
    raw, was = path.read_bytes(), path.stat()
    stem = f"{path.name}.backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    n = 1
    while True:
        to = path.with_name(stem if n == 1 else f"{stem}-{n}")
        try:
            fd = os.open(to, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            # The name is taken: the next number is tried.
            n += 1
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            keep_owner(f.fileno(), was)
            os.fsync(f.fileno())
        os.chmod(to, was.st_mode & 0o777)
    except BaseException:
        to.unlink(missing_ok=True)
        raise
    return to


def read_console_file(state_dir: str, raw: bytes | None = None,
                      seen: Callable[[bytes], None] | None = None) -> dict[str, Any]:
    """The values saved from the console (only CONSOLE_KEYS); {} when there are none. raw, seen: as for read_toml."""
    p = console_path(state_dir)
    try:
        if raw is None and not p.exists():
            return {}
    except OSError as e:          # a folder on the way that this person may not open
        raise SettingsError(f"state_dir cannot be read ({e.strerror or type(e).__name__})") from e
    return {k: v for k, v in _read_console(p, raw, seen)[0].items() if k in CONSOLE_KEYS}


def settings_path(path: str | os.PathLike[str] | None = None,
                  environ: dict[str, str] | None = None) -> str | os.PathLike[str] | None:
    """The settings file in use: the one given, else the one TW_S3_SETTINGS names, else the Debian package's when it is
    installed; None without any."""
    if chosen := path or _environ(environ).get(SETTINGS_ENV):
        return chosen
    return PACKAGED if environ is None and PACKAGED.is_file() else None


def is_packaged(chosen: str | os.PathLike[str] | None) -> bool:
    """Whether a settings file is the Debian package's, however it was named: as text (--settings, TW_S3_SETTINGS), as a Path, or by
    a link or another way to the same file."""
    return chosen is not None and os.path.realpath(Path(chosen).expanduser()) == os.path.realpath(PACKAGED)


def is_service_user() -> bool:
    """Whether this runs as the user the packaged service runs as: the owner of its state folder, or before its first
    start of the folder that one goes in."""
    owner = _owner(str(SERVICE_STATE))
    return (_owner(str(SERVICE_STATE.parent)) if owner is None else owner) == os.getuid()


def make_state_folder(folder: Path) -> None:
    """Make the state folder, owner-only. The Debian package's may be passed through (not listed): the command each
    person runs follows the settings the pages saved in it. Every other file in it is owner-only."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder == SERVICE_STATE and folder.stat().st_mode & 0o777 == 0o700:
        folder.chmod(0o711)


def _owner(folder: str) -> int | None:
    """The user number a folder belongs to; None when it is not there or cannot be looked at."""
    try:
        return os.stat(folder).st_uid
    except OSError:
        # The docstring: None when it is not there or cannot be looked at.
        return None


def own_state(service_state: str) -> str:
    """Where this person's own notes go on a machine with the Debian package: a private folder of theirs, so nothing
    is kept in a home folder and nobody reads another's. Only the service's own user keeps to the
    service's folder: root would follow a link that user put in it. That user is looked at first, as the service comes here
    too: it names its settings file in TW_S3_SETTINGS, and before its first start the state folder is not there yet."""
    if _owner(service_state) == os.getuid() or os.getuid() != 0 and is_service_user():
        return service_state
    folder = PEOPLE / str(os.getuid())
    try:
        folder.mkdir(mode=0o700, exist_ok=True)
        found = folder.lstat()
    except OSError as e:
        raise SettingsError(f"your own folder for undo notes, {folder}, cannot be made ({e.strerror}). Reinstall the "
                            "package: sudo apt install --reinstall tidewater-s3") from e
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid() or found.st_mode & 0o077:
        raise SettingsError(f"{folder} is not a private folder of yours, so nothing is kept in it. Ask who manages "
                            "this computer to remove it")
    return str(folder)


def load_settings(path: str | os.PathLike[str] | None = None, environ: dict[str, str] | None = None) -> Settings:
    """The settings: defaults, then the file given (or the one TW_S3_SETTINGS names), then the values saved
    from the console (console-settings.toml in the state folder), then TW_S3_* environment overrides.
    Anything wrong in them is a SettingsError of one line, naming the setting and where it was given."""
    try:
        return _load_settings(path, environ)
    except SettingsError as e:
        words = _shorter(str(e))
        if words == str(e):
            raise
        raise SettingsError(words) from e


def _shorter(words: str) -> str:
    """words with each very long value in them cut, and its length said: an error stays readable."""
    def cut(m: re.Match[str]) -> str:
        return f"{m.group(1)}{m.group(2)[:60]}...{m.group(1)} ({len(m.group(2))} characters)"
    for long in (r"(')([^']{300,})'", r'(")([^"]{300,})"', r"()([^\s/]{300,})"):
        words = re.sub(long, cut, words)
    return words


def _load_settings(path: str | os.PathLike[str] | None, environ: dict[str, str] | None,
                   use: dict[str, bytes] | None = None, seen: dict[str, tuple[Path, bytes]] | None = None) -> Settings:
    """load_settings, for last_good.py too. use: text to read in place of the "settings" or the "console" file.
    seen: gets each file that was read, with its path and what was in it, also when the load then fails."""
    use = use or {}
    seen = {} if seen is None else seen
    env = _environ(environ)
    chosen = settings_path(path, environ)
    s = Settings()
    file_keys: set[str] = set()
    if chosen:
        if problem := path_problem(str(chosen), own_home=True):
            raise SettingsError(f"the settings file's path {problem}")
        where = Path(chosen).expanduser()
        try:
            data = read_toml(chosen, use.get("settings"), lambda raw: seen.update(settings=(where, raw)))
        except AdminOnly:           # one plain line, with no file or place in it
            raise
        except SettingsError as e:
            if hasattr(e, "setting"):
                raise _in_file(e, where) from e
            if str(where) in str(e):
                raise
            raise SettingsError(f"{e} (in {where})") from e   # the kit's TOML error names no file
        try:
            data = without_retired(data)
            check_keys(data)
            s = kit.from_dict(Settings, data, s)
        except SettingsError as e:
            raise _in_file(e, where) from e
        file_keys = _set_keys(data)
    overrides = _from_env(env)
    state_dir = overrides.get("state_dir", s.state_dir)
    saved: dict[str, Any] = {}
    console_text = use.get("console")
    if problem := path_problem(state_dir, own_home=True):       # before the console's file is looked for in it
        raise _where_set(SettingsError(f"state_dir {problem}"), chosen, file_keys, saved, state_dir, overrides)
    try:
        saved = read_console_file(state_dir, console_text,
                                  lambda raw: seen.update(console=(console_path(state_dir), raw)))
        if saved:
            s = kit.from_dict(Settings, saved, s)
    except AdminOnly:
        raise
    except SettingsError as e:
        located = where_in_file(e, console_path(state_dir))
        if located is not e:
            raise located from e
        raise SettingsError(f"{console_path(state_dir)}: {e}") from e
    if overrides:
        try:
            s = kit.from_dict(Settings, overrides, s)
        except SettingsError as e:
            raise _where_set(e, chosen, file_keys, saved, state_dir, overrides) from e
    try:
        validate(s)
    except SettingsError as e:
        raise _where_set(e, chosen, file_keys, saved, state_dir, overrides) from e
    if is_packaged(chosen) and "state_dir" not in overrides:
        s = dataclasses.replace(s, state_dir=own_state(s.state_dir))
    from .mark import in_effect
    return in_effect(s)


def _in_file(error: SettingsError, path: Path) -> SettingsError:
    """where_in_file, naming the file at the end when no line could be found (a key written with escapes, say)."""
    located = where_in_file(error, path)
    return located if str(path) in str(located) else SettingsError(f"{error} (in {path})")


def _where_set(e: SettingsError, chosen: Any, file_keys: set[str], saved: dict[str, Any], state_dir: str,
               overrides: dict[str, Any]) -> SettingsError:
    """A failed check with where its setting was given in front: the TW_S3_ variable, else the console file's
    line, else the settings file's line (the value used is the last of those that sets it). A setting at its
    default names the next setting in the words that was given somewhere."""
    message = str(e)
    for key in _named(message, e):
        if key in overrides:
            return SettingsError(f"{ENV_PREFIX + key.upper()} (from the environment): {message}")
        if key in saved:
            located = where_in_file(SettingsError(message), console_path(state_dir), {key})
            if located is not None and str(located) != message:
                return SettingsError(f"{located} (a value saved from the console)")
            return SettingsError(f"{message} (the values saved from the console are in {console_path(state_dir)})")
        if key in file_keys and chosen:
            where = Path(chosen).expanduser()
            located = where_in_file(SettingsError(message), where, {key})
            return located if str(where) in str(located) else SettingsError(f"{message} (in {where})")
    if saved:
        return SettingsError(f"{message} (the values saved from the console are in {console_path(state_dir)})")
    return e


def toml_text(values: dict[str, Any]) -> str:
    """values as TOML, plain tables last. Any value a TOML file can hold is written; others are a TypeError."""
    def text(v: str) -> str:
        # Characters as themselves: JSON's way of writing an emoji, as two halves, is not TOML. DEL must be escaped.
        return json.dumps(v, ensure_ascii=False).replace(chr(127), "\\" + "u007f")

    def name(k: str) -> str:
        return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else text(k)

    def one(v: Any) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, str):
            return text(v)
        if isinstance(v, (list, tuple)):
            return "[" + ", ".join(one(x) for x in v) + "]"
        if isinstance(v, dict):
            return "{" + ", ".join(f"{text(str(k))} = {one(x)}" for k, x in v.items()) + "}"
        if isinstance(v, (date, time)):      # a datetime is a date too
            return v.isoformat()
        raise TypeError(f"cannot write {type(v).__name__} as TOML")
    head = ["# Settings saved from the console (Settings > S3). They win over the settings file;",
            "# TW_S3_* environment variables win over both. Written by tw-s3; edit with care."]
    lines, tables = [], []
    for k in sorted(values):
        v = values[k]
        if isinstance(v, dict):
            tables += ["", f"[{name(k)}]"] + [f"{text(str(kk))} = {one(vv)}" for kk, vv in v.items()]
        else:
            lines.append(f"{name(k)} = {one(v)}")
    return "\n".join(head + lines + tables) + "\n"


def write_console_file(state_dir: str, values: dict[str, Any]) -> Path:
    """Write the console's values (owner-only, written to a temporary name and renamed). Keys in the file that are not
    the console's (a newer version's, or put there by hand) stay in it. A file that cannot be read is not written over
    (SettingsError); one an earlier version wrote wrongly is copied first."""
    p = console_path(state_dir)
    make_state_folder(p.parent)
    others: dict[str, Any] = {}
    if p.exists():
        found, mended = _read_console(p)
        others = {k: v for k, v in found.items() if k not in CONSOLE_KEYS}
        if mended:
            backup_file(p)
    # A temp file of its own (owner-only), so two saves at once never write into one temp file or rename it away
    # from each other.
    write_whole(p, toml_text({**others, **{k: v for k, v in values.items() if k in CONSOLE_KEYS}}))
    if p.parent == SERVICE_STATE:
        p.chmod(_as_open_as_the_packages())
    return p


def _as_open_as_the_packages() -> int:
    """The mode for what the service writes beside the package's settings file: open to the computer's other users only where
    an administrator opened that file to them, as a command they run needs both."""
    try:
        return 0o600 | PACKAGED.stat().st_mode & 0o044
    except OSError:                 # no such file: closed
        return 0o640


def close_saved_files() -> None:
    """At the service's start: what older versions left open to everyone (0644), what the pages saved and the copies of the
    settings file, becomes as closed as the package's settings file is."""
    mode = _as_open_as_the_packages()
    for p in (SERVICE_STATE / CONSOLE_FILE, *PACKAGED.parent.glob(f"{PACKAGED.name}.backup-*")):
        with contextlib.suppress(OSError):      # not there, or not the service's own: it stays as it is
            if stat.S_IMODE(p.lstat().st_mode) == 0o644:
                p.chmod(mode)


def named_regions(regions: Iterable[str]) -> list[str]:
    """The regions of a list by name: each once and in order, without the "*" that stands for any other region."""
    return list(dict.fromkeys(r for r in regions if r != ANY_REGION))


def region_table(settings: Settings) -> list[dict[str, Any]]:
    """Each region in service: its KMS key, its access-log bucket and what can be made there."""
    out = []
    names = named_regions(settings.regions)   # a region listed twice: one row
    names += [r for r in dict.fromkeys((*settings.kms_keys, *settings.access_log_buckets)) if r not in names]
    for r in names:
        kms = settings.kms_keys.get(r)
        out.append({"region": r, "default": r == settings.default_region, "new_buckets": settings.allows_region(r),
                    "kms_key": kms, "access_log_bucket": settings.access_log_buckets.get(r),
                    "sensitivities": [s for s in settings.sensitivities if kms or s not in settings.kms_required]})
    if ANY_REGION in settings.regions:
        out.append({"region": ANY_REGION, "default": False, "new_buckets": True, "kms_key": None,
                    "access_log_bucket": None,
                    "sensitivities": [s for s in settings.sensitivities if s not in settings.kms_required]})
    return out
