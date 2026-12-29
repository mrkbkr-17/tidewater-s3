"""The no-governance test (a firm rule: this tool works alone).

It never imports anything from Tidewater, and its code and README never name governance
concepts. The checks and the word list are
the kit's (tidewater_toolkit.testing), so every tool checks the same things.
"""

from pathlib import Path

from conftest import IDC_GROUP_TERMS, S3_LOCK_TERMS, governance_word_problems

from tidewater_toolkit.testing import PRIVATE_MODULES, import_problems, scrub_problems

ROOT = Path(__file__).resolve().parents[1]
SOURCES = sorted((ROOT / "src").rglob("*.py"))
TEXTS = [*SOURCES, ROOT / "README.md", ROOT / "pyproject.toml", ROOT / "CHANGELOG.md"]

# Top-level modules the package may import: the standard library, boto3/botocore, the kit and itself.
ALLOWED_THIRD_PARTY = {"boto3", "botocore", "tidewater_toolkit", "tidewater_s3"}


def test_sources_found():
    assert len(SOURCES) >= 8


def test_no_tidewater_imports():
    assert import_problems(SOURCES, ALLOWED_THIRD_PARTY, PRIVATE_MODULES) == []


def test_no_governance_concepts_named(tmp_path):
    assert governance_word_problems(TEXTS, tmp_path) == []


def test_the_identity_center_exception_is_narrow():
    assert IDC_GROUP_TERMS.sub("", "identitystore:ListGroupMemberships list_group_memberships GroupMemberships") \
        == "  "
    assert IDC_GROUP_TERMS.sub("", "project membership, memberships, group membership") \
        == "project membership, memberships, group membership"


def test_the_s3_lock_exception_is_narrow():
    assert S3_LOCK_TERMS.sub("", 'mode "governance", governance=30, governance mode, s3:BypassGovernanceRetention') \
        == 'mode "", =30,  mode, '
    assert S3_LOCK_TERMS.sub("", "governance rules, data governance") == "governance rules, data governance"


def test_no_private_details():
    """Code, README and tests hold no account IDs (other than AWS's examples), emails or keys."""
    assert scrub_problems([*TEXTS, *sorted((ROOT / "tests").rglob("*.py"))]) == []
