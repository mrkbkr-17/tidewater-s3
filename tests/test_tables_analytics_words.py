"""Turning analytics on or off asks for no typed name, and says so nowhere; a delete still does, as only that can't be undone."""
from tidewater_s3 import tables as T
from tidewater_s3.apply import needs_name
from tidewater_s3.cli import _plan_text
from tidewater_s3.plan import Call, Plan


def plan(do="analytics", bucket="s3tablescatalog", operation="CreateCatalog", service="glue"):
    return Plan(bucket=bucket, region="us-east-1", account_id="111122223333", request={"do": do, "choice": "on"},
                calls=(Call(operation, {"Name": bucket}, "Turn on", service),), expected={}, notes=(), action="tables")


def test_analytics_dry_run_asks_for_no_name():
    for operation in ("CreateCatalog", "DeleteCatalog"):
        p = plan(operation=operation)
        assert not needs_name(p)
        assert _plan_text(p, None).endswith("Dry run: nothing was changed in AWS. Add --apply to make it.")
        assert "--confirm" not in _plan_text(p, "p.json")


def test_table_bucket_delete_still_asks_for_its_name():
    p = plan("delete", "twlt-tables", "DeleteTableBucket", "s3tables")
    assert needs_name(p)
    assert _plan_text(p, None).endswith("Add --apply and --confirm with the bucket name.")


def test_the_off_card_says_what_stops_what_stays_and_what_does_not_come_back():
    first, second = T.analytics_off_notes("us-east-1")
    assert first == ("Athena, Redshift and other AWS services will stop seeing this account's table buckets in us-east-1. "
                     "Your table buckets, tables and data stay as they are. You can turn it on again at any time.")
    assert "Lake Formation permissions" in second and "given again" in second
    for note in (first, second, *T.analytics_notes("us-east-1")):
        assert T.CATALOG not in note and "typed" not in note
