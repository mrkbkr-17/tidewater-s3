"""What the console's search (Ctrl K) finds of S3 besides names: the tasks, and everyday words for every tab and setting.

The manifest carries them (web.BucketsTool.manifest, console_settings.schema). A task only opens something that is there,
a tab or a form, and changes nothing by itself. Its label and line are shown; `words` are never
shown. An older console leaves all of it out and searches as before.

Limits, from the console's shape: 30 tasks, a label of 60 characters, a line of 120, 20 words each.
"""

from __future__ import annotations

from typing import Any

ADMINS = ["admin"]        # S3 is for admins alone; a console before the two groups still reads this

BUCKETS_PAGE = "/v1/pages/buckets"

# By the end of the tab's key: "" is the Buckets tab, whose key is the tool's own id.
TABS: dict[str, tuple[str, ...]] = {
    "overview": ("storage", "size", "cost", "summary", "dashboard", "total"),
    "": ("storage", "files", "folders", "s3", "list"),
    "clean-up": ("old files", "delete", "unused", "save space", "save money", "versions", "cheaper"),
    "accounts": ("organization", "other accounts", "every account"),
    "regions": ("location", "country", "data center", "where"),
    "tables": ("iceberg", "table buckets", "analytics", "database"),
}

GROUP_ROLE = ("sign-in", "role", "team", "sso", "permission")     # each Identity Center group's own field
FIELDS: dict[str, tuple[str, ...]] = {
    # Owner list
    "owner_directory": ("sso", "single sign-on", "users", "people", "directory"),
    "directory_refresh_hours": ("sso", "sync", "refresh", "update", "directory"),
    "owners_from_buckets": ("people", "users", "suggest"),
    "owner_people": ("users", "names", "colleague", "add person"),
    "owner_groups": ("teams", "department", "names"),
    # Groups
    "group_grants": ("team", "share", "permission", "sso", "members"),
    # Regions
    "regions": ("location", "country", "europe", "where", "data center"),
    # Bucket names
    "name_pattern": ("naming", "rename", "template", "prefix"),
    "reserved_names": ("blocked", "forbidden", "not allowed", "naming"),
    "account_regional_names": ("naming", "suffix", "account number", "unique"),
    # New bucket defaults
    "default_environment": ("dev", "test", "prod", "production", "start value"),
    "default_retention": ("expire", "keep", "old files", "lifecycle", "start value"),
    "default_storage": ("tier", "archive", "glacier", "intelligent-tiering", "cheaper"),
    # Rules for every bucket
    "kms_everywhere": ("kms", "security", "customer managed", "encrypted", "encryption"),
    "retention_presets": ("expire", "keep", "days", "lifecycle", "delete files"),
    "never_delete": ("keep forever", "expire", "retention", "lifecycle"),
    "min_retention_days": ("minimum", "least", "keep", "expire", "days"),
    "max_retention_days": ("maximum", "most", "keep", "expire", "days"),
    "old_version_days": ("old versions", "history", "restore", "undo", "retention", "delete", "old files"),
    "unfinished_upload_days": ("multipart", "clean up", "incomplete", "broken upload", "save space"),
    "layouts": ("directories", "structure", "template", "landing", "raw"),
    # Nightly check
    "check_time": ("schedule", "time", "scan", "night", "hour"),
    "stale_check_hours": ("late", "overdue", "missed", "warning", "alert"),
    # In the console
    "home_lead": ("start page", "dashboard", "first card"),
    "menu_label": ("rename", "title", "sidebar"),
    # Numbers and costs
    "cost_tags": ("labels", "bill", "billing", "split costs", "spend"),
    "request_metrics_offer": ("cloudwatch", "monitoring", "requests", "traffic"),
    "request_metrics_cents_per_month": ("cloudwatch", "cost", "monitoring", "requests"),
    "stats_refresh_hours": ("cloudwatch", "refresh", "update", "size"),
    "size_limit_gb": ("quota", "maximum", "alert", "full"),
    "size_warn_percent": ("quota", "threshold", "alert", "warning", "almost full"),
    "tip_min_saving_cents": ("save money", "cheaper", "advice", "minimum"),
    "monthly_budget_dollars": ("money", "limit", "bill", "spend", "cost"),
}


def tab_words(plugin_id: str, key: str) -> list[str]:
    """The everyday words of one of the manifest's tabs, by its key."""
    return list(TABS["" if key == plugin_id else key.removeprefix(f"{plugin_id}-")])


def field_words(key: str) -> list[str]:
    """The everyday words of one setting. A group's sign-in role is a field for each group, all with the same words."""
    return list(FIELDS[key] if key in FIELDS else GROUP_ROLE)


def tasks(plugin_id: str, new_bucket: str, scan_cents_per_gb: int, *, scanning: bool, on: bool = True) -> list[dict[str, Any]]:
    """The manifest's `tasks`. new_bucket: the address of the New bucket form. scanning: whether this install offers
    malware scanning (offered.py); its task is left out where no page has the button. on: whether S3 is connected and not off
    for now. While it is not, only New bucket stays, and it opens the Buckets page: the console
    shows S3's setup there, or Connect again. A page and not a tab, as the console drops a task whose tab is not in its menu."""
    new = {"key": "new-bucket", "label": "New bucket", "line": "Make a bucket that follows your rules.",
           "words": ["create", "add", "make", "storage", "encryption", "encrypted"], "common": True}
    if not on:
        return [{**new, "who": ADMINS, "opens": {"page": BUCKETS_PAGE}}]
    buckets, clean_up = {"tab": plugin_id}, {"tab": f"{plugin_id}-clean-up"}
    return [
        {**new, "who": ADMINS, "opens": {"form": new_bucket}},
        {"key": "old-files", "label": "Find old files to delete", "line": "Opens Clean up.",
         "words": ["clean up", "unused", "versions", "space", "cheaper", "save money", "storage"], "common": True,
         "who": ADMINS, "opens": clean_up},
        {"key": "who-can-open", "label": "See who can open a bucket", "line": "Everyone with access, and why.",
         "words": ["share", "permission", "public", "private", "security"], "common": True, "who": ADMINS,
         "opens": buckets},
        {"key": "own-key", "label": "Encrypt a bucket with your own key", "line": "Choose the bucket, then Encryption.",
         "words": ["encryption", "kms", "customer managed", "secure"], "who": ADMINS, "opens": buckets},
        *([{"key": "malware-scanning", "label": "Turn on malware scanning",
            "line": f"AWS charges about ${scan_cents_per_gb / 100:.2f} for each GB scanned.",
            "words": ["virus", "threat", "guardduty", "security", "scan", "infected"], "who": ADMINS,
            "opens": buckets}] if scanning else []),
        {"key": "give-access", "label": "Give someone access to a bucket", "line": "For one person or a group.",
         "words": ["share", "permission", "grant", "allow", "read"], "who": ADMINS, "opens": buckets},
        {"key": "size-limit", "label": "Set a size limit for a bucket",
         "line": "Tidewater warns you when the bucket is over it.", "words": ["quota", "maximum", "alert", "full"],
         "who": ADMINS, "opens": buckets},
    ]
