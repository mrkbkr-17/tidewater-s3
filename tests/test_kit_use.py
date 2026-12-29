"""Buckets on the shared kit (K1): its allow-list, its environment overrides."""

import pytest
from tidewater_s3.aws import ALLOWED, AwsAccess
from tidewater_s3.settings import SettingsError, load_settings
from tidewater_toolkit.aws import CallRefused


class Session:
    def __init__(self, **kwargs):
        pass

    def client(self, service, region_name=None):
        return Raw()


class Raw:
    def get_bucket_tagging(self, **params):
        return {"TagSet": []}

    def delete_object(self, **params):  # pragma: no cover - must never be reached
        raise AssertionError("sent")


def test_object_calls_are_refused_before_they_are_sent():
    s3 = AwsAccess(session_factory=Session).s3("us-east-1")
    assert s3.get_bucket_tagging(Bucket="b") == {"TagSet": []}
    for method in ("delete_object", "get_object", "put_object", "delete_objects", "put_bucket_acl",
                   "put_object_retention", "put_object_legal_hold"):
        with pytest.raises(CallRefused):
            getattr(s3, method)
    # Listing (to see a bucket is empty) and the bucket's default object lock (S6) are bucket calls, not object calls.
    assert not any("Object" in op and not op.startswith("List") and not op.endswith("ObjectLockConfiguration")
                   for op in ALLOWED["s3"])


def test_environment_overrides_the_settings_file(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text('managed_by = "from-file"\nregions = ["eu-west-1"]\n')
    s = load_settings(f, environ={"TW_S3_MANAGED_BY": "from-env"})
    assert (s.managed_by, s.regions) == ("from-env", ("eu-west-1",))
    s = load_settings(environ={"TW_S3_SETTINGS": str(f), "TW_S3_REGIONS": "us-east-1,*"})
    assert s.regions == ("us-east-1", "*") and s.managed_by == "from-file"
    with pytest.raises(SettingsError, match="'cn-north-1' is in AWS China"):
        load_settings(environ={"TW_S3_REGIONS": "cn-north-1"})
