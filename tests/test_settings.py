import pytest
from tidewater_s3.settings import Settings, SettingsError, from_dict, load_settings

KEY = "arn:aws:kms:eu-west-1:111122223333:key/abcd"


def test_defaults_are_valid_and_neutral():
    s = Settings()
    from_dict({}, s)  # validates
    assert s.default_region == "us-east-1"
    assert "edw" not in s.name_pattern and s.managed_by == "tidewater-s3"


def test_flat_and_grouped_tables_read_the_same():
    flat = from_dict({"regions": ["eu-west-1", "us-east-1"], "kms_keys": {"eu-west-1": KEY}})
    grouped = from_dict({"where": {"regions": ["eu-west-1", "us-east-1"]}, "keys": {"kms_keys": {"eu-west-1": KEY}}})
    assert flat == grouped and flat.default_region == "eu-west-1"


@pytest.mark.parametrize("data, words", [
    ({"nonsense": 1}, "unknown setting"),
    ({"name_pattern": "{owner}-{purpose}"}, "{account}"),
    ({"name_pattern": "{owner}-{purpose}-{account}-{colour}"}, "may use only"),
    ({"name_pattern": "X_{owner}-{purpose}-{account}"}, "lowercase"),
    ({"regions": []}, "at least one"),
    ({"regions": ["mars-1"]}, "standard AWS region"),
    ({"kms_keys": {"us-east-1": KEY}}, "another region"),
    ({"kms_sensitivities": ["secret"]}, "subset"),
    ({"min_retention_days": 10, "max_retention_days": 5}, "retention"),
    ({"retention_presets": {"forever": 99999}}, "outside"),
    ({"extra_tags": {"ManagedBy": "x"}}, "set by the tool"),
    ({"extra_tags": {"aws:foo": "x"}}, "kept by AWS"),
    ({"extra_tags": {"a,b": "x"}}, "not a valid tag"),
    ({"old_version_days": True}, "whole number"),
    ({"access_log_buckets": {"us-east-1": "Bad_Name"}}, "not a bucket name"),
])
def test_bad_settings_are_refused_with_a_reason(data, words):
    with pytest.raises(SettingsError, match=None) as e:
        from_dict(data)
    assert words in str(e.value)


def test_load_from_file_and_env(tmp_path, monkeypatch):
    f = tmp_path / "buckets.toml"
    f.write_text('managed_by = "acme-buckets"\n[tags]\nextra_tags = {Project = "demo"}\n')
    assert load_settings(f).managed_by == "acme-buckets"
    monkeypatch.setenv("TW_S3_SETTINGS", str(f))
    assert load_settings().extra_tags == {"Project": "demo"}
    monkeypatch.delenv("TW_S3_SETTINGS")
    assert load_settings() == Settings()


def test_missing_or_broken_file(tmp_path):
    with pytest.raises(SettingsError, match="not found"):
        load_settings(tmp_path / "nope.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("regions = [")
    with pytest.raises(SettingsError, match="TOML"):
        load_settings(bad)


def test_token_file_sits_inside_the_console_folder():
    # The live console runs in a container that sees only ~/.config/tidewater-console (2026-12-15:
    # "its token file cannot be read"). The token must live there, at a ~ path both sides expand.
    from tidewater_s3.settings import Settings
    assert Settings().token_file.startswith("~/.config/tidewater-console/")
