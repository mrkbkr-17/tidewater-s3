"""Read recent successful bucket writes during the saved check. Keep no raw CloudTrail records."""

import json
import re
import time
from datetime import datetime, timedelta, timezone

from .aws import SESSION_NAME, USER_AGENT
from .state import iso

SOURCE = "s3.amazonaws.com"
MAX_PAGES = 100


def change(event, buckets, start, end):
    """The activity row for one CloudTrail event, None unless it is a change that succeeded on one of these buckets and was
    not made by this tool. An event that cannot be read is no row."""
    try:
        data = json.loads(event["CloudTrailEvent"])
        when = event["EventTime"]
        action = data["eventName"]
        bucket = data["requestParameters"]["bucketName"]
        identity = data["userIdentity"]
        if (data["eventSource"] != SOURCE or data["eventCategory"] != "Management"
                or data["readOnly"] is not False or data.get("errorCode") or data.get("errorMessage")
                or bucket not in buckets or not start <= when <= end
                or not re.fullmatch(r"(Put|Delete|Create|Update)[A-Za-z]+", action)
                or not isinstance(identity, dict) or not identity.get("type")
                or USER_AGENT in data.get("userAgent", "").split()
                or (identity["type"] == "AssumedRole" and identity.get("arn", "").endswith(f"/{SESSION_NAME}"))):
            return None
        return {"at": iso(when.timestamp()), "bucket": bucket, "kind": "change", "outside": True,
                "what": f"Outside Tidewater · {action} · {bucket}", "tone": "attention",
                "details": "CloudTrail management event"}
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return None


def refresh(state, aws, buckets):
    """Read the last 90 days of changes made outside the tool, region by region, and keep them in the state folder. A region
    that cannot be read keeps the list it had."""
    by_region = {}
    for item in buckets:
        if item.get("region") and item.get("bucket"):
            by_region.setdefault(item["region"], set()).add(item["bucket"])
    end = datetime.fromtimestamp(state.clock(), timezone.utc)
    start = end - timedelta(days=90)
    for region, names in by_region.items():
        rows = {}
        query = dict(StartTime=start, EndTime=end, MaxResults=50,
                     LookupAttributes=[{"AttributeKey": "ReadOnly", "AttributeValue": "false"}])
        try:
            client = aws.client("cloudtrail", region)
            for page in range(MAX_PAGES):
                if page:
                    time.sleep(0.51)  # two lookups per second per region
                response = client.lookup_events(**query)
                for event in response["Events"]:
                    row = change(event, names, start, end)
                    if row and isinstance(event.get("EventId"), str) and event["EventId"]:
                        rows[event["EventId"]] = row
                if not response.get("NextToken"):
                    break
                query["NextToken"] = response["NextToken"]
            result = list(rows.values())
            partial = bool(response.get("NextToken"))
        except Exception:
            # Missing permission or interrupted lookup. Preserve the previous regional snapshot.
            result, partial = None, True
        try:
            state.save_outside(region, result, partial)
        except OSError:
            # The state folder takes no files (keep.StateFolderError): the last list stays, and the pages say the folder is full.
            continue
