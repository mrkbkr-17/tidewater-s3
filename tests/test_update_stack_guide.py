"""The guide's steps for updating a connected install's stack, held to the template they are about. Offline."""
import re
import subprocess
import sys
from pathlib import Path

from tidewater_s3 import connect as C

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs" / "connect-aws.md").read_text(encoding="utf-8")
SECTION = GUIDE.split("## Updating the stack of a connected install\n")[1].split("\n## ")[0]
VALUES = {"BucketRegion": "us-east-1", "TidewaterAddress": "https://box.example:8443", "ReturnKey": "k" * 32,
          "ComputerCertificate": "-----BEGIN CERTIFICATE----- AAAA -----END CERTIFICATE-----"}


def test_the_command_writes_the_template(tmp_path):
    command = re.search(r"^/opt/tidewater/s3/python/bin/python3 -I -c \"(.+)\" > tidewater-s3-setup\.yaml$", SECTION, re.M)
    out = subprocess.run([sys.executable, "-I", "-c", command[1]], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert out.stdout == C.template() and not list(tmp_path.iterdir())


def test_it_is_the_setup_file_without_its_answers():
    """The same parameters and resources, so AWS keeps the stack's own values and changes only what the version changed."""
    plain, filled = C.document(), C.document(defaults=VALUES)
    assert not any("Default" in p for p in plain["Parameters"].values())
    for p in filled["Parameters"].values():
        del p["Default"]
    assert plain == filled


def test_the_way_to_the_stack_is_on_the_page_of_a_connected_s3():
    """The console links to the stack only once S3 is off for now or disconnected, so the steps go to AWS by themselves."""
    first = SECTION.split("### 2. Give it to AWS\n")[1].split("\n3. ")[0]
    assert "**Settings**, then **AWS connection**, then **S3 settings**" in first and "`CloudFormation`" in first
    assert "Open the stack in AWS" not in SECTION and "Disconnect from AWS" not in GUIDE


def test_the_guide_names_every_resource_and_no_other_depends_on_the_role():
    made = C.document()["Resources"]
    assert all(f"`{name}`" in SECTION for name in made)
    assert not any("TidewaterRole" in str(r) for name, r in made.items() if name != "TidewaterRole")
