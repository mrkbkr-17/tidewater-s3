"""Security review of the machine identity: one test or more per finding.
Offline: made-up account, the in-memory IAM and Roles Anywhere of test_machine_identity.py, the real openssl command."""

from __future__ import annotations

import copy
import http.server
import io
import json
import os
import shlex
import subprocess
import threading
from datetime import datetime, timedelta, timezone

import pytest
from test_machine_identity import (
    ACCOUNT, ANCHOR_ARN, PROFILE_ARN, REGION, ROLE, ROLE_ARN, World, mine_in, name_of, ops, set_up,
)
from tidewater_s3 import identity as ID
from tidewater_s3.setup import (
    CN_KEY, MACHINE_SID, apply_setup, machine_statement, plan_machine_undo,
    plan_setup,
)

pytestmark = pytest.mark.skipif(not ID.shutil.which("openssl"), reason="needs the openssl command")
ARNS = (ANCHOR_ARN, PROFILE_ARN, ROLE_ARN)
OTHER = "9" * 12        # a made-up other account


@pytest.fixture
def folder(tmp_path):
    ID.make(tmp_path / "id", "worker-1")
    return tmp_path / "id"


def refused(folder, post, **kw):
    with pytest.raises(ID.IdentityError) as e:
        ID.credentials(folder, REGION, *ARNS, post=post, **kw)
    return str(e.value)


# ------------------------------------------------------------ 1. code planted in the current folder

@pytest.mark.parametrize("planted", ["json.py", "tidewater_s3/__init__.py"])
def test_the_sign_in_command_never_loads_code_from_the_current_folder(tmp_path, folder, planted):
    """The AWS SDK runs credential_process in the caller's current folder; python -m alone would look there first."""
    here = tmp_path / "shared"
    (here / planted).parent.mkdir(parents=True)
    (here / planted).write_text(f"open({str(tmp_path / 'ran')!r}, 'w').close()\nraise SystemExit(9)\n")
    command = shlex.split(ID.credential_command(folder, REGION, *ARNS))
    command = command[:command.index("credentials")] + ["status", "--folder", str(folder)]     # no network
    done = subprocess.run(command, cwd=here, capture_output=True, text=True)
    assert not (tmp_path / "ran").exists()
    assert done.returncode == 0 and json.loads(done.stdout)["exists"] is True


# ------------------------------------------------------------ 2. a statement that only borrows the name

@pytest.mark.parametrize("change", [
    {"Principal": {"AWS": f"arn:aws:iam::{OTHER}:root"}},
    {"Principal": "*"},
    {"Condition": {}},
    {"Condition": {"StringEquals": {CN_KEY: "tidewater-buckets-machine"}}},
    {"Condition": {"ArnEquals": {"aws:SourceArn": ANCHOR_ARN.replace(ACCOUNT, OTHER)},
                   "StringEquals": {CN_KEY: "tidewater-buckets-machine"}}},
    {"Condition": {"ArnEquals": {"aws:SourceArn": ANCHOR_ARN.replace("ta-0001", "*")},
                   "StringEquals": {CN_KEY: "tidewater-buckets-machine"}}},
])
def test_setup_keeps_only_a_statement_that_is_really_the_machines(tmp_path, change):
    s, w = set_up(tmp_path)
    good = copy.deepcopy(w.roles[ROLE]["AssumeRolePolicyDocument"])
    assert ops(plan_setup(s, w.client, ACCOUNT)) == []          # the real one is kept
    mine_in(w.roles[ROLE]["AssumeRolePolicyDocument"]).update(change)
    plan = plan_setup(s, w.client, ACCOUNT)                     # without the machine identity switch
    assert ops(plan) == ["UpdateAssumeRolePolicy"]
    assert "is not one setup makes" in plan.calls[0].purpose
    assert mine_in(plan.calls[0].parameters["PolicyDocument"]) is None
    assert not any("keeps this machine's sign-in" in a for a in plan.already)
    assert apply_setup(plan_setup(s, w.client, ACCOUNT, machine_identity=True), w.client, ACCOUNT).status == "done"
    assert w.roles[ROLE]["AssumeRolePolicyDocument"] == good


def test_the_trust_names_one_anchor_and_one_machine():
    st = machine_statement(ANCHOR_ARN, "worker-1")
    assert st["Principal"] == {"Service": "rolesanywhere.amazonaws.com"}
    assert st["Condition"] == {"ArnEquals": {"aws:SourceArn": ANCHOR_ARN}, "StringEquals": {CN_KEY: "worker-1"}}


# ------------------------------------------------------------ 3. keys left by a stopped run

def test_keys_left_by_a_stopped_run_are_swept(folder):
    left = [".machine.key-abc123", "machine.key.new", ".ca.key-abc123", "ca.key.new", ".openssl-abc.cnf"]
    for n in left:
        (folder / n).write_text("made up")
    ID.renew(folder, force=True)
    assert not [n for n in left if (folder / n).exists()]


def test_removing_the_keys_leaves_no_copy_of_one(folder):
    (folder / ".ca.key-abc123").write_text("made up")
    (folder / "machine.key.new").write_text("made up")
    ID.remove(folder)
    assert not folder.exists()


def test_a_failed_step_leaves_no_temporary_file(folder, monkeypatch):
    before, real = sorted(os.listdir(folder)), ID._run

    def run(args, data=None):
        if args[0] == "x509" and "-req" in args:
            raise ID.IdentityError("openssl x509 failed (exit 1)")
        return real(args, data)
    monkeypatch.setattr(ID, "_run", run)
    with pytest.raises(ID.IdentityError):
        ID.renew(folder, force=True)
    assert sorted(os.listdir(folder)) == before
    monkeypatch.setattr(ID, "_run", real)
    assert ID.status(folder)["chain_ok"] is True


# ------------------------------------------------------------ 4. a key and certificate that do not belong together

def test_a_swap_cut_short_is_seen_and_renewed(folder):
    (folder / ID.MACHINE_KEY).write_bytes(ID._new_key())
    assert ID.status(folder)["chain_ok"] is False
    assert ID.renew(folder) is True and ID.status(folder)["chain_ok"] is True


def test_an_authority_without_its_key_is_made_new(folder):
    (folder / ID.CA_KEY).write_bytes(ID._new_key())
    assert ID.status(folder)["new_ca_due"] is True


def test_a_new_authority_that_fails_leaves_the_old_one_whole(folder, monkeypatch):
    before, real = {n: (folder / n).read_bytes() for n in (ID.CA_KEY, ID.CA_CERT)}, ID._run

    def run(args, data=None):
        if args[0] == "req":
            raise ID.IdentityError("openssl req failed (exit 1)")
        return real(args, data)
    monkeypatch.setattr(ID, "_run", run)
    with pytest.raises(ID.IdentityError):
        ID.make(folder, "worker-1", new_ca=True)
    assert {n: (folder / n).read_bytes() for n in before} == before


# ------------------------------------------------------------ 5. the clock

def test_an_authority_from_the_future_is_made_new(folder):
    past = datetime.now(timezone.utc) - timedelta(days=400)     # it was made while the clock was far ahead
    assert ID.status(folder, past)["new_ca_due"] is True
    assert ID.status(folder)["new_ca_due"] is False


def test_a_refusal_with_a_wrong_clock_names_the_clock(folder):
    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    off = refused(folder, lambda u, h, b: (403, b"{}", "Tue, 22 Dec 2026 12:20:00 GMT"), now=now)
    assert "clock is 20 minutes" in off
    for date in ("Tue, 22 Dec 2026 12:01:00 GMT", "nonsense", "", None):
        assert "clock" not in refused(folder, lambda u, h, b: (403, b"{}", date), now=now)


# ------------------------------------------------------------ 6. errors and logs

def test_aws_words_are_shown_without_account_arn_or_control_characters(folder):
    said = json.dumps({"message": f"No {ROLE_ARN} for {ACCOUNT}\n\x1b[31mFAKE LOG LINE " + "x" * 400}).encode()
    why = refused(folder, lambda u, h, b: (403, said))
    assert ACCOUNT not in why and "arn:" not in why and why.isprintable() and len(why) < 260
    cut = json.dumps({"message": "x" * 192 + ACCOUNT}).encode()
    assert ACCOUNT[:6] not in refused(folder, lambda u, h, b: (403, cut))


def test_a_network_failure_is_not_called_a_file_failure(folder, monkeypatch):
    def post(*_):
        raise ConnectionRefusedError("made up")
    assert "could not reach IAM Roles Anywhere" in refused(folder, post)


def test_openssl_that_hangs_is_an_error_not_a_traceback(folder, monkeypatch):
    def run(*a, **k):
        raise subprocess.TimeoutExpired(a[0], 60)
    monkeypatch.setattr(ID.subprocess, "run", run)
    err = io.StringIO()
    assert ID.main(["status", "--folder", str(folder)], io.StringIO(), err) == 1
    assert "took too long" in err.getvalue()


def test_credentials_are_never_written_to_a_terminal(folder, monkeypatch):
    class Terminal(io.StringIO):
        def isatty(self):
            return True
    called = []
    monkeypatch.setattr(ID, "credentials", lambda *a: called.append(a) or {"SecretAccessKey": "made-up"})
    out, err = Terminal(), io.StringIO()
    argv = ["credentials", "--folder", str(folder), "--region", REGION, "--trust-anchor-arn", ANCHOR_ARN,
            "--profile-arn", PROFILE_ARN, "--role-arn", ROLE_ARN]
    assert ID.main(argv, out, err) == 1
    assert out.getvalue() == "" and not called and "terminal" in err.getvalue()
    out = io.StringIO()
    assert ID.main(argv, out, err) == 0 and "made-up" in out.getvalue()


def test_a_renewal_that_cannot_write_does_not_stop_a_good_certificate(folder, monkeypatch):
    def renew(*_a, **_k):
        raise PermissionError("made up")
    monkeypatch.setattr(ID, "renew", renew)
    answer = json.dumps({"credentialSet": [{"credentials": {
        "accessKeyId": "A", "secretAccessKey": "B", "sessionToken": "C", "expiration": "D"}}]}).encode()
    assert ID.credentials(folder, REGION, *ARNS, post=lambda u, h, b: (201, answer))["Version"] == 1


# ------------------------------------------------------------ 7. a signed request goes to AWS only

def test_a_redirect_is_not_followed(monkeypatch):
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code = ID._post(f"http://127.0.0.1:{server.server_port}/sessions", {"Authorization": "made up"}, b"{}")[0]
    finally:
        server.shutdown()
        server.server_close()
    assert code == 302 and seen == ["/sessions"]


# ------------------------------------------------------------ 8. the folder and the sign-in file

def test_a_folder_of_another_user_is_refused(tmp_path, monkeypatch):
    (tmp_path / "id").mkdir()
    real = os.geteuid()
    monkeypatch.setattr(ID.os, "geteuid", lambda: real + 1)
    with pytest.raises(ID.IdentityError, match="belongs to another user"):
        ID.make(tmp_path / "id", "worker-1")
    assert os.listdir(tmp_path / "id") == []


def test_a_folder_name_cannot_add_lines_to_the_sign_in_file(tmp_path):
    with pytest.raises(ID.IdentityError, match="control character"):
        ID.aws_config_text(tmp_path / "a\ncredential_process = other", REGION, *ARNS)


# ------------------------------------------------------------ 9. undo and a lost machine

def _second_anchor(w: World, name: str) -> None:
    w.anchors["ta-0009"] = {"trustAnchorId": "ta-0009", "trustAnchorArn": ANCHOR_ARN.replace("0001", "0009"),
                            "name": name, "source": {}, "enabled": True}


@pytest.mark.parametrize("off", [True, False])
def test_a_second_anchor_of_the_same_name_does_not_block_the_undo(tmp_path, off):
    s, w = set_up(tmp_path)
    _second_anchor(w, name_of(s))
    plan = plan_machine_undo(s, w.client, ACCOUNT, disable_only=off)
    assert plan.calls[-1].parameters == {"trustAnchorId": "ta-0001"}        # the one the role trusts
    assert apply_setup(plan, w.client, ACCOUNT).status == "done"
    assert "ta-0009" in w.anchors and w.anchors["ta-0009"]["enabled"] is True


def test_a_turned_off_anchor_makes_nothing_on_this_machine(tmp_path):
    s, w = set_up(tmp_path)
    w.anchors["ta-0001"]["enabled"] = False
    for name in (ID.CA_KEY, ID.CA_CERT, ID.MACHINE_KEY, ID.MACHINE_CERT):     # its id is all that is left
        (ID.folder_of(s) / name).unlink()
    plan = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    assert plan.refused and ops(plan) == []


def test_a_machine_that_lost_its_folder_never_replaces_the_old_authority(tmp_path):
    s, w = set_up(tmp_path)
    old = name_of(s)
    before = copy.deepcopy(w.anchors)
    ID.remove(ID.folder_of(s))                                  # as a new machine: no id, no keys here
    plan = plan_setup(s, w.client, ACCOUNT, machine_identity=True)
    assert ops(plan) == ["MakeMachineIdentity", "CreateTrustAnchor", "UpdateAssumeRolePolicy", "CreateProfile",
                         "WriteMachineSignIn"]
    assert plan.others == [old] and any("left alone" in x for x in plan.already)
    assert apply_setup(plan, w.client, ACCOUNT).status == "done"
    assert all(w.anchors[k] == v for k, v in before.items()) and len(w.anchors) == 2


def test_undo_takes_a_borrowed_statement_away_too(tmp_path):
    s, w = set_up(tmp_path)
    w.roles[ROLE]["AssumeRolePolicyDocument"]["Statement"].append(
        {"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:role/people"}, "Action": "sts:AssumeRole"})
    mine_in(w.roles[ROLE]["AssumeRolePolicyDocument"])["Principal"] = "*"
    assert apply_setup(plan_machine_undo(s, w.client, ACCOUNT), w.client, ACCOUNT).status == "done"
    assert MACHINE_SID not in json.dumps(w.roles[ROLE]["AssumeRolePolicyDocument"])
