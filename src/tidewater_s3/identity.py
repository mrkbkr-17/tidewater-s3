"""This machine's own AWS identity (IAM Roles Anywhere): a key made here, never a person's sign-in.

`tw-s3 setup` with machine identity (setup.plan_setup(machine_identity=True)) plans, beside the tool's role:

1. on this machine: a small certificate authority (an EC P-256 key and a self-signed CA certificate) and a machine
   key with a certificate the CA signs, kept in `<state_dir>/machine-identity/` (the folder 0700, every file 0600,
   owned by the user the tool runs as: the service user under the .deb);
2. in AWS: a Roles Anywhere trust anchor holding the CA certificate, a profile naming the tool's role, and one
   statement in the role's trust that lets Roles Anywhere hand out that role only for this trust anchor and only to
   a certificate whose subject CN is this machine's name.

Each machine has a short random id of its own (the file `machine-id` in that folder), which is the end of its name
everywhere: the anchor, the profile, the certificate and the trust statement. Two machines that share a role never
touch each other's parts.

Afterwards the tool signs in as the role by itself: an AWS config file in the same folder names a profile whose
`credential_process` is this module (`python -P -m tidewater_s3.identity credentials ...`). It signs Roles Anywhere's
CreateSession request with the machine key (AWS's SigV4-X509 scheme, built here on Python's standard library and the
`openssl` command), so no extra binary is needed. AWS's own rolesanywhere-credential-helper (`aws_signing_helper`)
does the same and can be named instead (aws_config_text(signer="aws_signing_helper")).

Keys never leave this folder and are never printed: openssl reads them from their files; the one place a secret is
written to standard output is the credentials command, whose output is the AWS SDK's to read (credential_process).

The machine certificate lasts a year (MACHINE_DAYS) and is made again here, with a new key, when fewer than
RENEW_DAYS are left (renew(); the credentials command does it on its own): no AWS change is needed, as the trust
anchor holds the CA and the trust pins the CN. The CA lasts five years (CA_DAYS); a new one needs setup again
(the plan then shows the trust anchor's certificate being replaced).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from tidewater_toolkit.files import write_private

WINDOWS = os.name == "nt"
if not WINDOWS:
    import fcntl    # Linux and macOS only, as in state.py and alive.py: nothing here may need it to load on Windows

# The keys are kept safe by who owns their folder and by owner-only file rights, which Windows does not have in this
# form, so nothing is made, changed or signed there; reading what is (not) there still works (status(), machine_id()).
# The words are written where they are raised (_not_on_windows), so the error catalogue's scan reads them.

FOLDER_NAME = "machine-identity"
CA_KEY, CA_CERT = "ca.key", "ca.pem"
MACHINE_KEY, MACHINE_CERT = "machine.key", "machine.pem"
AWS_CONFIG = "aws-config"
MACHINE_ID = "machine-id"
LOCK = ".lock"
ALL_FILES = (CA_KEY, CA_CERT, MACHINE_KEY, MACHINE_CERT, AWS_CONFIG, MACHINE_ID, LOCK)

CA_DAYS = 1825          # five years; a new CA means setup again (a new certificate in the trust anchor)
MACHINE_DAYS = 365      # the machine certificate: made again here, with a new key, before it runs out
RENEW_DAYS = 30         # the machine certificate is made again when fewer days than this are left
CA_RENEW_DAYS = 90      # setup plans a new CA when fewer days than this are left
SESSION_SECONDS = 3600
MAX_ANSWER = 1 << 20    # CreateSession's answer is a few KB
CLOCK_MINUTES = 5       # AWS refuses a signature whose time is more than this off its own
PROFILE_NAME = "tidewater-s3-machine"   # the profile in the folder's own AWS config file (never ~/.aws/config)
ALGORITHM = "AWS4-X509-ECDSA-SHA256"
SERVICE = "rolesanywhere"

ID_RE = re.compile(r"[0-9a-f]{8}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
REGION_RE = re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]")
ARN_RE = re.compile(r"arn:aws[a-z-]*:(rolesanywhere|iam):[a-z0-9-]*:[0-9]{12}:[A-Za-z0-9+=,.@_/:-]{1,512}")

_OPENSSL_CONFIG = """\
[req]
distinguished_name = dn
prompt = no
[dn]
[ca_ext]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[machine_ext]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = clientAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
"""


class IdentityError(Exception):
    """Plain words for the person; never a key, a certificate's private part or a credential."""


def folder_of(settings: Any) -> Path:
    """The identity's folder: inside the tool's own state folder (state_dir), never a person's ~/.aws or ~/.ssh."""
    return Path(settings.state_dir).expanduser() / FOLDER_NAME


def check_name(name: str) -> str:
    """The machine's name (the certificate's subject CN): letters, digits, '.', '_', '-', at most 63."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise IdentityError(f"{name!r} cannot be a machine name: use letters, digits, '.', '_' and '-', at most 63")
    return name


def new_id() -> str:
    """A short random id for a machine: 8 hexadecimal characters."""
    return secrets.token_hex(4)


def machine_id(folder: Path) -> str:
    """This machine's own id, kept in its folder; "" when it has none yet."""
    try:
        text = (folder / MACHINE_ID).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):  # no machine id yet, or a damaged one: "" is "not set up", which the caller says
        return ""
    return text if ID_RE.fullmatch(text) else ""


# ------------------------------------------------------------ openssl

def _openssl() -> str:
    # The system's own first, so a folder early on PATH cannot stand in for it.
    found = next((p for p in ("/usr/bin/openssl", "/bin/openssl") if os.access(p, os.X_OK)), None) or shutil.which("openssl")
    if not found:
        raise IdentityError("the openssl command is not installed; the machine identity needs it "
                            "(on Debian and Ubuntu: the openssl package)")
    return found


def _run(args: Sequence[str], data: bytes | None = None) -> bytes:
    """openssl with these arguments; its output. A failure says which step, never what was given to it."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}     # nothing else from the caller's
    try:
        done = subprocess.run([_openssl(), *args], input=data, capture_output=True, check=False, timeout=60, env=env)
    except subprocess.TimeoutExpired:
        raise IdentityError(f"openssl {args[0]} took too long and was stopped") from None
    if done.returncode != 0:
        raise IdentityError(f"openssl {args[0]} failed (exit {done.returncode})")
    return done.stdout


@contextlib.contextmanager
def _config(folder: Path) -> Iterator[str]:
    fd, path = tempfile.mkstemp(prefix=".openssl-", suffix=".cnf", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(_OPENSSL_CONFIG)
        yield path
    finally:
        with contextlib.suppress(FileNotFoundError):  # already gone is the wanted end
            os.unlink(path)


def _serial() -> str:
    """A random positive serial number: 126 random bits in 16 bytes (RFC 5280: positive, at most 20 bytes; the
    CA/Browser rules ask for at least 64 random bits). Never zero, never negative."""
    return "0x" + format(secrets.randbits(126) | (1 << 126), "x")


# ------------------------------------------------------------ files

def _not_on_windows() -> None:
    if WINDOWS:
        raise IdentityError("Machine identity (this computer's own AWS sign-in) is not available on Windows: it keeps "
                            "its keys safe with file rights that Windows does not have. Use it on Linux or macOS")


def _ensure_folder(folder: Path) -> None:
    _not_on_windows()
    if folder.is_symlink():
        raise IdentityError(f"{folder} is a link; the machine identity's folder must be a real folder")
    # A state folder made here is owner-only too (the service's own may be 0711, so people can pass through it; this
    # folder stays 0700 inside it either way).
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.stat().st_uid != os.geteuid():    # its owner could swap the files in it, whatever their rights
        raise IdentityError(f"{folder} belongs to another user; run setup as the user the tool runs as")
    os.chmod(folder, 0o700)


def _write_private(path: Path, data: bytes) -> None:
    """A file of the machine's sign-in, readable by its owner only. The name beside it is one _leftovers knows: a run that
    is stopped may leave a key there."""
    write_private(path, data, prefix=f".{path.name}-", error=lambda e: e)


@contextlib.contextmanager
def _locked(folder: Path) -> Iterator[None]:
    """One maker or reader of the key and certificate pair at a time (renewal swaps both files). Every writer in this
    folder holds it, so a temporary file found here was left by a run that was stopped: it may hold a key, and goes."""
    _not_on_windows()       # before the lock file is made: nothing is left behind there
    fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        for p in _leftovers(folder):
            with contextlib.suppress(OSError):  # a leftover that can't be removed now is tried again on the next run
                p.unlink()
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _leftovers(folder: Path) -> list[Path]:
    """Temporary files of _write_private, _config and _issue that a stopped run did not take away."""
    def ours(name: str) -> bool:
        return (name.startswith((".openssl-", *(f".{n}-" for n in ALL_FILES)))
                or name in {f"{n}.new" for n in ALL_FILES})
    return [p for p in folder.iterdir() if ours(p.name) and (p.is_symlink() or p.is_file())]


def _new_key() -> bytes:
    return _run(["genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"])


# ------------------------------------------------------------ what is there

@dataclass(frozen=True)
class CertInfo:
    """What a certificate says of itself: its name, serial number and the time it is good for."""
    subject_cn: str
    serial: int
    not_before: datetime
    not_after: datetime

    def days_left(self, now: datetime | None = None) -> int:
        """Whole days until it runs out; below 0 when it has."""
        return (self.not_after - (now or datetime.now(timezone.utc))) // timedelta(days=1)


def _when(text: str) -> datetime:
    # openssl's own form: "Dec 21 12:00:00 2027 GMT" (a one-digit day has two spaces before it)
    return datetime.strptime(" ".join(text.split()), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)


def cert_info(path: Path) -> CertInfo:
    """Read a certificate's name, serial number and dates with openssl."""
    out = _run(["x509", "-noout", "-subject", "-serial", "-startdate", "-enddate", "-nameopt", "RFC2253",
                "-in", str(path)]).decode("ascii", "replace")
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    cn = re.search(r"(?:^|,)CN=([^,]*)", fields.get("subject", ""))
    return CertInfo(cn.group(1) if cn else "", int(fields["serial"], 16), _when(fields["notBefore"]),
                    _when(fields["notAfter"]))


def key_fits(key: Path, cert: Path) -> bool:
    """The certificate is for this key (they are two files: a stop between the two swaps leaves a pair that is not)."""
    try:
        return (_run(["pkey", "-pubout", "-in", str(key)]).split()
                == _run(["x509", "-noout", "-pubkey", "-in", str(cert)]).split())
    except IdentityError:
        return False


def chain_ok(folder: Path) -> bool:
    """The machine certificate is signed by this folder's CA (strict X.509 rules) and is for the machine key here."""
    if not key_fits(folder / MACHINE_KEY, folder / MACHINE_CERT):
        return False
    try:
        # Only this folder's CA counts: the system's trusted authorities are not loaded.
        out = _run(["verify", "-x509_strict", "-no-CApath", "-no-CAstore", "-CAfile", str(folder / CA_CERT),
                    str(folder / MACHINE_CERT)])
    except IdentityError:
        return False
    return out.strip().endswith(b": OK")


def key_matches(folder: Path) -> bool:
    """The machine key is the one the machine certificate was made for (key_fits on this folder's pair)."""
    return key_fits(folder / MACHINE_KEY, folder / MACHINE_CERT)


def ca_pem(folder: Path) -> str:
    """The CA certificate (public), as the trust anchor holds it."""
    return (folder / CA_CERT).read_text(encoding="ascii").strip() + "\n"


def status(folder: Path, now: datetime | None = None) -> dict[str, Any]:
    """What is on this machine, in numbers and yes/no only (no key, no certificate text):
    exists, name, ca_days_left, machine_days_left, chain_ok, private (folder 0700 and every file 0600),
    renew_due (the machine certificate is due to be made again), new_ca_due (setup should make a new CA)."""
    out: dict[str, Any] = {"folder": str(folder), "exists": False}
    if not all((folder / n).is_file() for n in (CA_KEY, CA_CERT)):
        return out
    ca = cert_info(folder / CA_CERT)
    # A CA made while the clock was ahead is refused by AWS until that day comes: make it again, as an old one.
    out.update(exists=True, ca_days_left=ca.days_left(now),
               new_ca_due=(ca.days_left(now) < CA_RENEW_DAYS or ca.not_before > (now or datetime.now(timezone.utc))
                           or not key_fits(folder / CA_KEY, folder / CA_CERT)))
    if all((folder / n).is_file() for n in (MACHINE_KEY, MACHINE_CERT)):
        leaf = cert_info(folder / MACHINE_CERT)
        out.update(name=leaf.subject_cn, machine_days_left=leaf.days_left(now),
                   renew_due=leaf.days_left(now) < RENEW_DAYS or not key_matches(folder), chain_ok=chain_ok(folder))
    else:
        out.update(name=None, machine_days_left=None, renew_due=True, chain_ok=False)
    out["private"] = private_ok(folder)
    return out


def private_ok(folder: Path) -> bool:
    """The folder is 0700 and every file in it is 0600 (nobody but the owner can read a key)."""
    if stat.S_IMODE(folder.stat().st_mode) & 0o077:
        return False
    return all(stat.S_IMODE((folder / n).stat().st_mode) & 0o077 == 0 for n in ALL_FILES if (folder / n).exists())


# ------------------------------------------------------------ making it

def make(folder: Path, name: str, new_ca: bool = False, now: datetime | None = None, own_id: str = "") -> dict[str, Any]:
    """Make what is missing: the CA (kept when there, unless new_ca), and the machine key and certificate (made again
    when missing, not signed by this CA, for another name, or due for renewal). own_id: this machine's id, kept first,
    so a run that stops after it carries on under the same name. Returns status()."""
    check_name(name)
    if own_id and not ID_RE.fullmatch(own_id):
        raise IdentityError("a machine id is 8 letters a to f and digits")
    _ensure_folder(folder)
    with _locked(folder), _config(folder) as cfg:
        if own_id:
            _write_private(folder / MACHINE_ID, (own_id + "\n").encode("ascii"))
        if new_ca or not all((folder / n).is_file() for n in (CA_KEY, CA_CERT)):
            new_key, new_cert = folder / (CA_KEY + ".new"), folder / (CA_CERT + ".new")
            try:
                _write_private(new_key, _new_key())
                _write_private(new_cert, _run([
                    "req", "-x509", "-new", "-key", str(new_key), "-sha256", "-days", str(CA_DAYS), "-subj",
                    f"/CN={name} CA", "-config", cfg, "-extensions", "ca_ext", "-set_serial", _serial()]))
                os.replace(new_key, folder / CA_KEY)
                os.replace(new_cert, folder / CA_CERT)
            finally:
                for p in (new_key, new_cert):
                    with contextlib.suppress(FileNotFoundError):  # already gone is the wanted end
                        p.unlink()
            _issue(folder, name, cfg, now)
        else:
            leaf = folder / MACHINE_CERT
            fresh = (leaf.is_file() and (folder / MACHINE_KEY).is_file() and chain_ok(folder) and key_matches(folder)
                     and cert_info(leaf).subject_cn == name and cert_info(leaf).days_left(now) >= RENEW_DAYS)
            if not fresh:
                _issue(folder, name, cfg, now)
        for n in ALL_FILES:     # a file made by hand with looser rights is tightened
            if (folder / n).exists():
                os.chmod(folder / n, 0o600)
    return status(folder, now)


def _issue(folder: Path, name: str, cfg: str, now: datetime | None) -> None:
    """A new machine key and a certificate for it, signed by the CA, never outliving it."""
    ca_left = cert_info(folder / CA_CERT).days_left(now)
    if ca_left < 2:
        raise IdentityError("this machine's certificate authority has run out: run setup with machine identity again")
    key = _new_key()
    _write_private(folder / (MACHINE_KEY + ".new"), key)
    try:
        csr = _run(["req", "-new", "-key", str(folder / (MACHINE_KEY + ".new")), "-subj", f"/CN={name}",
                    "-config", cfg])
        cert = _run(["x509", "-req", "-CA", str(folder / CA_CERT), "-CAkey", str(folder / CA_KEY),
                     "-set_serial", _serial(), "-days", str(min(MACHINE_DAYS, ca_left - 1)), "-sha256",
                     "-extfile", cfg, "-extensions", "machine_ext"], csr)
        _write_private(folder / (MACHINE_CERT + ".new"), cert)
        os.replace(folder / (MACHINE_KEY + ".new"), folder / MACHINE_KEY)
        os.replace(folder / (MACHINE_CERT + ".new"), folder / MACHINE_CERT)
    finally:
        for n in (MACHINE_KEY + ".new", MACHINE_CERT + ".new"):
            with contextlib.suppress(FileNotFoundError):  # already gone is the wanted end
                os.unlink(folder / n)


def renew(folder: Path, now: datetime | None = None, force: bool = False) -> bool:
    """Make the machine key and certificate again when due (or force). True when it did. Decided under the lock, so
    two sign-ins at once renew once."""
    _not_on_windows()
    if not (folder / CA_CERT).is_file():
        raise IdentityError("there is no machine identity here; run setup with machine identity first")
    with _locked(folder):
        st = status(folder, now)
        if not st["exists"]:
            raise IdentityError("there is no machine identity here; run setup with machine identity first")
        if not (force or st["renew_due"] or not st["chain_ok"]):
            return False
        name = st.get("name") or ""
        if not name:
            raise IdentityError("the machine certificate is missing and its name is not known; run setup again")
        with _config(folder) as cfg:
            _issue(folder, name, cfg, now)
    return True


def remove(folder: Path) -> list[str]:
    """Delete the keys, certificates and config file of this folder (only on the person's explicit request).
    Returns the names deleted. The folder goes too when nothing else is in it."""
    gone: list[str] = []
    if not folder.is_dir():
        return gone
    with _locked(folder):       # not beside a renewal; this also takes away what a stopped run left
        for n in ALL_FILES:
            p = folder / n
            if p.is_file() and not p.is_symlink():
                p.unlink()
                gone.append(n)
    with contextlib.suppress(OSError):  # a folder still holding other files is left; the caller lists what was removed
        folder.rmdir()
    return gone


# ------------------------------------------------------------ the AWS config file

def credential_command(folder: Path, region: str, trust_anchor_arn: str, profile_arn: str, role_arn: str,
                       signer: str = "builtin", python: str | None = None) -> str:
    """The credential_process line. builtin: this module; aws_signing_helper: AWS's own helper (must be on PATH)."""
    for arn in (trust_anchor_arn, profile_arn, role_arn):
        if not ARN_RE.fullmatch(arn):
            raise IdentityError("not an ARN: the trust anchor, profile and role must be named by their ARNs")
    if not REGION_RE.fullmatch(region):
        raise IdentityError(f"{region!r} is not an AWS region")
    if not str(folder).isprintable():
        raise IdentityError("the state folder's name has a line break or another control character; pick another")
    if signer == "builtin":
        # -P: the AWS SDK runs this in whatever folder the person is in; without it Python would look for modules
        # there first, and a json.py planted in a shared folder would run as the person.
        args = [python or sys.executable, "-P", "-m", "tidewater_s3.identity", "credentials", "--folder", str(folder),
                "--region", region]
    elif signer == "aws_signing_helper":
        args = ["aws_signing_helper", "credential-process", "--certificate", str(folder / MACHINE_CERT),
                "--private-key", str(folder / MACHINE_KEY)]
    else:
        raise IdentityError("signer is builtin or aws_signing_helper")
    args += ["--trust-anchor-arn", trust_anchor_arn, "--profile-arn", profile_arn, "--role-arn", role_arn]
    return " ".join(shlex.quote(a) for a in args)


def aws_config_text(folder: Path, region: str, trust_anchor_arn: str, profile_arn: str, role_arn: str,
                    signer: str = "builtin", python: str | None = None, profile: str = PROFILE_NAME) -> str:
    """profile "default": the file's default section (the container's /data/aws/config)."""
    command = credential_command(folder, region, trust_anchor_arn, profile_arn, role_arn, signer, python)
    head = "[default]" if profile == "default" else f"[profile {profile}]"
    return (f"# Made by tw-s3 setup (machine identity). The tool signs in with\n"
            f"#   AWS_CONFIG_FILE={folder / AWS_CONFIG} AWS_PROFILE={profile}\n"
            f"{head}\nregion = {region}\ncredential_process = {command}\n")


def config_arns(folder: Path) -> dict[str, str] | None:
    """The region and the three ARNs the folder's own sign-in file names (public names, no secret); None when there
    is no such file, or it is damaged."""
    try:
        return arns_in((folder / AWS_CONFIG).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        # The docstring: None when there is no such file, or it is damaged.
        return None


def arns_in(text: str) -> dict[str, str] | None:
    """config_arns() for the text of a sign-in file."""
    line = next((l for l in text.splitlines() if l.startswith("credential_process = ")), "")
    try:
        args = shlex.split(line.partition(" = ")[2])
    except ValueError:                  # a quote that never ends
        return None
    out = {}
    for flag, key in (("--region", "region"), ("--trust-anchor-arn", "trust_anchor_arn"),
                      ("--profile-arn", "profile_arn"), ("--role-arn", "role_arn")):
        if flag in args[:-1]:
            out[key] = args[args.index(flag) + 1]
    region = re.search(r"^region = (\S+)$", text, re.MULTILINE)
    if region:
        out.setdefault("region", region.group(1))
    return out if len(out) == 4 else None


def write_aws_config(folder: Path, region: str, trust_anchor_arn: str, profile_arn: str, role_arn: str,
                     signer: str = "builtin", python: str | None = None) -> Path:
    """Write the folder's own AWS config file, so the AWS SDK signs in with this machine's key. Returns its path."""
    _ensure_folder(folder)
    path = folder / AWS_CONFIG
    text = aws_config_text(folder, region, trust_anchor_arn, profile_arn, role_arn, signer, python)
    with _locked(folder):
        _write_private(path, text.encode("utf-8"))
    return path


def config_is(folder: Path, region: str, trust_anchor_arn: str, profile_arn: str, role_arn: str,
              signer: str = "builtin", python: str | None = None) -> bool:
    """Whether that file says exactly this already, so setup writes it only when something differs."""
    try:
        return (folder / AWS_CONFIG).read_text(encoding="utf-8") == aws_config_text(
            folder, region, trust_anchor_arn, profile_arn, role_arn, signer, python)
    except (OSError, IdentityError):  # can't be read or worked out: "not the same", so the caller writes it again
        return False


# ------------------------------------------------------------ signing in (SigV4-X509)

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def session_request(folder: Path, region: str, trust_anchor_arn: str, profile_arn: str, role_arn: str,
                    now: datetime | None = None, seconds: int = SESSION_SECONDS) -> tuple[str, dict[str, str], bytes]:
    """Roles Anywhere's CreateSession as AWS's signing process for it describes (SigV4 with the X.509 certificate:
    the certificate's serial number as the credential, the machine key's ECDSA signature over SHA-256).
    Returns (url, headers, body)."""
    if not REGION_RE.fullmatch(region):
        raise IdentityError(f"{region!r} is not an AWS region")
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    host = f"{SERVICE}.{region}.amazonaws.com"
    body = json.dumps({"durationSeconds": seconds, "profileArn": profile_arn, "roleArn": role_arn,
                       "trustAnchorArn": trust_anchor_arn}, separators=(",", ":")).encode("utf-8")
    der = _run(["x509", "-outform", "DER", "-in", str(folder / MACHINE_CERT)])
    x509 = base64.b64encode(der).decode("ascii")
    headers = {"content-type": "application/json", "host": host, "x-amz-date": amz_date, "x-amz-x509": x509}
    signed = ";".join(sorted(headers))
    canonical = "\n".join(["POST", "/sessions", "", *(f"{k}:{headers[k]}" for k in sorted(headers)), "", signed,
                           _sha256(body)])
    scope = f"{day}/{region}/{SERVICE}/aws4_request"
    to_sign = "\n".join([ALGORITHM, amz_date, scope, _sha256(canonical.encode("utf-8"))])
    signature = _run(["dgst", "-sha256", "-sign", str(folder / MACHINE_KEY)], to_sign.encode("utf-8")).hex()
    serial = cert_info(folder / MACHINE_CERT).serial
    out = {"Content-Type": headers["content-type"], "Host": host, "X-Amz-Date": amz_date, "X-Amz-X509": x509,
           "Authorization": f"{ALGORITHM} Credential={serial}/{scope}, SignedHeaders={signed}, Signature={signature}"}
    return f"https://{host}/sessions", out, body


# Not the toolkit's setup.signin: this one waits 30 seconds, as a slow first sign-in needs, and that one 8.
def _post(url: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes, str]:
    """(status, body, the answer's Date header). A redirect is not followed: the signed request is for AWS only."""
    import urllib.error
    import urllib.request

    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_: Any, **__: Any) -> None:
            return None

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(Stay).open(req, timeout=30) as answer:      # https to AWS only
            return answer.status, answer.read(MAX_ANSWER), answer.headers.get("Date", "")
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read(MAX_ANSWER), e.headers.get("Date", "")


def _aws_words(raw: bytes) -> str:
    """AWS's own message, fit for a log: one line, at most 200 characters, no ARN, account number, key or token."""
    from .redact import aws_said    # only when AWS refuses: the credentials command starts without it
    try:
        text = str(json.loads(raw).get("message", ""))
    except (ValueError, AttributeError):
        return ""
    return aws_said(text)[:200].strip()


def _clock_off(date: Any, now: datetime) -> int:
    """How many minutes this machine's clock is off AWS's (the answer's Date header); 0 when not known or close."""
    from email.utils import parsedate_to_datetime
    try:
        theirs = parsedate_to_datetime(date)
        minutes = int(abs((now - theirs).total_seconds()) // 60)
    except (TypeError, ValueError, AttributeError):
        return 0
    return minutes if minutes >= CLOCK_MINUTES else 0


def credentials(folder: Path, region: str, trust_anchor_arn: str, profile_arn: str, role_arn: str,
                post: Callable[[str, dict[str, str], bytes], tuple[Any, ...]] | None = None,
                now: datetime | None = None) -> dict[str, Any]:
    """The role's keys for credential_process (Version 1). Renews the machine certificate first when it is due."""
    import http.client
    post = post or _post        # looked up now, so a test that puts a stand-in in its place is never passed by
    with contextlib.suppress(IdentityError, OSError):   # a renewal that fails must not stop a certificate still good
        renew(folder, now)
    with _locked(folder):
        url, headers, body = session_request(folder, region, trust_anchor_arn, profile_arn, role_arn, now)
    try:
        code, raw, *date = post(url, headers, body)
    except (OSError, http.client.HTTPException):
        raise IdentityError("could not reach IAM Roles Anywhere: check the network and this machine's clock") from None
    if code != 201 and code != 200:
        minutes = _clock_off(date[0] if date else None, now or datetime.now(timezone.utc))
        if minutes:
            raise IdentityError(f"IAM Roles Anywhere refused the sign-in: this machine's clock is {minutes} minutes "
                                "off AWS's; set it right and try again")
        if code == 429 or code >= 500:      # not a no: AWS did not look at the sign-in
            raise IdentityError("IAM Roles Anywhere is busy; try again in a minute")
        why = _aws_words(raw)
        raise IdentityError("IAM Roles Anywhere refused the sign-in" + (f": {why}" if why else ""))
    try:
        keys = json.loads(raw)["credentialSet"][0]["credentials"]
        return {"Version": 1, "AccessKeyId": keys["accessKeyId"], "SecretAccessKey": keys["secretAccessKey"],
                "SessionToken": keys["sessionToken"], "Expiration": keys["expiration"]}
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise IdentityError("IAM Roles Anywhere's answer was not understood") from e


# ------------------------------------------------------------ command line (credential_process)

# door.OFF, which is not loaded here (a test holds the two together).
OFF = ("S3 is off for now, so nothing is sent to AWS: to use it again, choose Connect again in the console, under Settings, "
       "AWS connection.")
USAGE = ("usage: python -P -m tidewater_s3.identity credentials --folder DIR --region R --trust-anchor-arn A "
         "--profile-arn P --role-arn R\n       python -P -m tidewater_s3.identity status --folder DIR\n"
         "       python -P -m tidewater_s3.identity renew --folder DIR [--force]\n")


def main(argv: Sequence[str] | None = None, out: Any = None, err: Any = None) -> int:
    """The command the AWS SDK runs (credentials), and status and renew for a person. Returns the exit code."""
    import argparse
    out, err = out or sys.stdout, err or sys.stderr
    p = argparse.ArgumentParser(prog="python -P -m tidewater_s3.identity", usage=USAGE, add_help=True)
    p.add_argument("command", choices=("credentials", "status", "renew"))
    p.add_argument("--folder", required=True)
    p.add_argument("--region")
    p.add_argument("--trust-anchor-arn")
    p.add_argument("--profile-arn")
    p.add_argument("--role-arn")
    p.add_argument("--force", action="store_true")
    args = p.parse_args(argv)
    folder = Path(args.folder)
    try:
        if args.command == "status":
            out.write(json.dumps(status(folder), indent=2) + "\n")
        elif args.command == "renew":
            out.write("renewed\n" if renew(folder, force=args.force) else "not due\n")
        else:
            if not all((args.region, args.trust_anchor_arn, args.profile_arn, args.role_arn)):
                err.write(USAGE)
                return 2
            if getattr(out, "isatty", lambda: False)():
                raise IdentityError("the credentials command prints secret keys for the AWS SDK to read, never to a "
                                    "terminal; use status to look at this machine's identity")
            from . import paused as PAUSED
            if PAUSED.marked(folder.parent):        # whoever asks: the AWS CLI with this computer's files too
                raise IdentityError(OFF)
            out.write(json.dumps(credentials(folder, args.region, args.trust_anchor_arn, args.profile_arn,
                                             args.role_arn)) + "\n")
    except (IdentityError, OSError) as e:
        err.write(f"tw-s3 machine identity: {e}\n" if isinstance(e, IdentityError)
                  else f"tw-s3 machine identity: could not read or write the files in {folder}\n")
        return 1
    return 0


if __name__ == "__main__":     # pragma: no cover
    raise SystemExit(main())
