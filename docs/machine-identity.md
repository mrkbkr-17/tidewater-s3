# Machine identity (IAM Roles Anywhere)

After setup, the machine running Tidewater S3 signs in to AWS by itself, as the tool's narrow role, with a key made on
the machine. No person's sign-in (and no long-lived access key) is kept on it.

## What setup makes

With machine identity asked for (the console's first setup, or `tw-s3 setup --machine-identity`), the setup plan gains these steps, each shown in plain words with its exact details, and each "already there"
on a second run:

1. **On this machine (no AWS call):** a small certificate authority (an EC P-256 key and a self-signed CA certificate,
   five years) and a machine key with a certificate the CA signs (one year), in `<state_dir>/machine-identity/`.
   The certificate's subject CN is the machine's name, `<role_name>-machine-<id>`. The id is 8 random characters (0 to 9,
   a to f), made once and kept in that folder (`machine-id`).
2. **A Roles Anywhere trust anchor** of that name, holding the CA certificate (source
   `CERTIFICATE_BUNDLE`).
3. **One statement in the role's trust** (Sid `TidewaterMachineIdentity<id>`): `rolesanywhere.amazonaws.com` may hand
   out the role (with `sts:TagSession` and `sts:SetSourceIdentity`, which Roles Anywhere needs) only when
   `aws:SourceArn` is that trust anchor and the certificate's CN (`aws:PrincipalTag/x509Subject/CN`) is the
   machine's name. Every other machine's statement stays as it is, and so does the one for
   the people `role_trusted` names. The whole AWS account may no longer use this role.
4. **A Roles Anywhere profile** of the same name that hands out only the tool's role, for an hour at a time.
5. **On this machine (no AWS call):** an AWS config file, `<state_dir>/machine-identity/aws-config`, with the profile
   `tidewater-s3-machine`. The tool runs with `AWS_CONFIG_FILE` and `AWS_PROFILE` set to them. It never writes to a
   person's `~/.aws`.

The settings name the role (`role_arn`) and the account (`account_id`). A person can use the role when
`role_trusted` names them. With `sudo`, S3's settings use the computer's own sign-in. Files, and `tw-s3 setup`, always use the person's own sign-in. The service's own sign-in already is the role: when its keys come from a
`credential_process`, it asks AWS once who it is (`GetCallerIdentity`) and does not switch to itself.

## From the console (the Debian package)

The console's first setup shows one step of this tool, **Connect AWS**, only when the settings file in use is the
package's (`/etc/tidewater/s3/settings.toml`). What you press on each page is in the [Connect AWS guide](connect-aws.md).

- **On this computer, before AWS:** the certificate authority and the machine key of step 1 above are made when the
  setup file is. The setup file (`tidewater-s3-setup.yaml`) is a CloudFormation template with three answers filled in:
  the region, the address Tidewater runs at, and the CA certificate (public: it holds no password or key).
- **In AWS, made by you:** you upload the file on AWS's own page and choose Submit. One stack, named `tidewater-s3`,
  makes the role with its rules and trust (the ones `tw-s3 setup` makes), the trust anchor, the profile, and the
  region's encryption key with its alias. The tool makes nothing in AWS here.
- **Back on this computer:** AWS's link brings back one value, which names the account, the region, the trust anchor
  and the profile. It is not a password: without this computer's key it signs no one in. The tool then tests it:
  it signs in as the computer, lists the buckets, and tries to open one file, expecting to be refused. That is its
  only call to AWS, and it changes nothing there.
- **After the test said yes:** it writes the computer's sign-in file, the settings (`role_arn`, `account_id`, the
  region and its key) and the service's own AWS config (`/var/lib/tidewater/s3/state/aws/config`), and the running service
  picks them up.

**To undo it:** Settings, AWS connection in the console, then Disconnect in the row of Amazon S3. It takes away those settings lines, the service's
sign-in, and this computer's sign-in file, keys and certificates, with no call to AWS; the stack is deleted by its
owner on AWS's page, and the key stays. A sign-in made by `tw-s3 setup` is not the stack's, and is left alone.

## From the command line

A dry run shows the steps; `--apply` makes them:

```
tw-s3 setup --machine-identity
tw-s3 setup --machine-identity --apply
tw-s3 setup --remove-machine-identity
tw-s3 setup --remove-machine-identity --apply
```

The undo takes away this computer's parts in AWS and leaves its keys here. With it:

- `--delete-machine-keys` deletes the keys on this computer too.
- `--disable-only` only turns the trust anchor off, for a computer that is lost.
- `--machine ID` means another computer, by the last 8 characters of its name.

With the Debian package the key belongs to the service's user, so run these as that user, with your own AWS sign-in passed
on. In a shell where you are signed in to AWS as someone who may manage IAM, put the sign-in in that shell:

```
eval "$(aws configure export-credentials --profile NAME --format env)"
```

Then run setup as the service's user:

```
sudo --preserve-env=AWS_ACCESS_KEY_ID,AWS_SECRET_ACCESS_KEY,AWS_SESSION_TOKEN -u tidewater tw-s3 setup --machine-identity
```

After `--apply` it writes the service's files itself and says to restart the service.

## Two computers in one account

Each computer has a name of its own, so they share the role and nothing else. A plan names the others it finds and leaves
them alone, and an undo takes away only this computer's parts. A role's trust policy may hold 2,048 characters unless
AWS raised that for the account; each computer takes about 500, so about three fit. When there is no room, setup says so
before it makes anything. Take away a computer you no longer use, or ask AWS for a higher limit.

If the `machine-id` file is lost, setup makes this computer a new name; take the old one away with `--machine ID`.

## How the machine signs in

The profile's `credential_process` runs `python -P -m tidewater_s3.identity credentials`. It signs Roles Anywhere's
CreateSession request with the machine key (AWS's SigV4-X509 signing: the certificate's serial number as the
credential, an ECDSA signature over SHA-256), using only Python's standard library and the `openssl` command. No
extra program is needed. AWS's own `aws_signing_helper` (rolesanywhere-credential-helper) does the same job and can be
named in the config file instead (`identity.aws_config_text(signer="aws_signing_helper")`). It is not packaged here.

## From the web setup (install contract)

The console's "AWS changes" step asks for it with one plan option in the install input that `tw-s3-image setup plan`
and `setup apply` read on standard input:

```json
{"contract": "v1", "step": "plan", "cloud": {"...": "the admin's short-lived sign-in"},
 "options": {"machine_identity": true}}
```

With it, the plan holds the machine steps above and no runner user or access key. After apply, the settings file
gets `account_id` (no `role_arn`), `/data/aws/config` gets a `[default]` profile with the machine's
`credential_process`, and the read-back is one sign-in by the machine itself. Without `options`, or with
`machine_identity` false, nothing changes. Any other option, or a value that is not true or false, is refused.

## The live test

`scripts/live_machine_identity.py --i-have-the-owners-yes [--profile tw-sandbox]`, in order: plan; save the role's trust and
permission policies, then apply only the machine parts (the trust gets only the machine statement added; the role's
permissions are never touched); sign in once with the machine identity; list buckets (count only); undo (keys too);
compare the trust word for word and the permission policies with the saved copy. Without the flag it refuses. It
refuses to start if the role already has a machine statement or a trust anchor or profile of that name exists. It
prints plain results only, never keys, ARNs or account numbers.

Live sandbox test passed 2026-12-22: AWS accepted the built-in signer, and the role was unchanged word for word afterwards.

## Lifetimes and renewal

- Machine certificate: one year. When fewer than 30 days are left, it is made again on the machine with a **new key**
  (the sign-in command does this before signing in). Nothing changes in AWS, because the trust anchor holds the CA and
  the trust names the CN.
- Certificate authority: five years. When fewer than 90 days are left, setup plans a new one and shows the trust
  anchor's certificate being replaced. That step needs someone allowed to change IAM.
- `python -P -m tidewater_s3.identity status --folder DIR` shows days left, whether the chain is good and whether the
  files are private. It shows numbers and yes or no only, never a key.

## Security self-review

**Who can read the key.** The folder is 0700 and every file in it is 0600, owned by the user the tool runs as (under
the .deb, the service's own user `tidewater-s3`, with `state_dir` `/var/lib/tidewater/s3/state`). Files are written in one step with those rights
from the start. Setup tightens a file whose rights were loosened, and the status command reports it. A folder that is
a link is refused. Root on the machine can read the key, as with any file key.
The CA key is kept beside the machine key so the machine certificate can be renewed without a person. It opens nothing
the machine key does not (the trust only accepts the machine's own CN, for the same role), but it lasts longer: a copied
machine key works until its certificate runs out (a year at most), a copied CA key until the CA does (five years).
Renewal does not shut a copied key out. Only turning the anchor off, the undo, or a new CA in the anchor does.

**What the trust conditions prevent.**
- Another trust anchor (another account's, or one made by hand in this account) cannot be used to get the role:
  `aws:SourceArn` must be this anchor.
- A certificate from this CA with another name cannot get the role: the CN must match.
- The profile hands out only the tool's role, and the role itself may never read, write or delete objects (its
  explicit deny is unchanged). A stolen key gets no more than the tool's own rights.
- Sessions last an hour at most. A certificate that has run out is refused by AWS.

**If the machine is lost or stolen.** Turn the trust anchor off: in the AWS console (IAM Roles Anywhere, Trust
anchors, Disable), or from another computer with
`tw-s3 setup --remove-machine-identity --machine ID --disable-only --apply` (one call, `DisableTrustAnchor`). From then on no certificate of that CA can sign in. Sessions already handed out last at most
an hour. Setup never turns a disabled anchor or profile back on: it says so and leaves it.

**Clock.** Each sign-in is signed with this machine's time, and AWS refuses a request more than a few minutes off. The
certificates start at the moment they are made, so a clock that runs ahead makes a new certificate that AWS sees as
"not yet valid" until real time catches up. Keep the machine's automatic time on. The refusal's own words are shown
(see docs/errors.md).

**What lands in errors and logs.** openssl's own output is never shown: a failed step reads `openssl STEP failed (exit
N)`. Roles Anywhere's refusal shows only its `message`, cut to 200 characters. `status` shows days and yes or no. The
sign-in command writes the role's keys to standard output, which is what `credential_process` requires; the AWS SDK
reads them there, and nothing logs them.

**Files around openssl.** Keys are made by `openssl genpkey` to a pipe and written by the tool straight to an
owner-only file (written aside in the same 0700 folder, then renamed). openssl reads keys only from those files. The
small openssl settings file it needs is made in the same folder and deleted at once. A renewal writes the new key and
certificate aside first, and the old ones stay until both are ready. A key left beside a certificate it does not
belong to (a renewal cut off between the two renames) is found (`key_matches`) and made again. openssl is run from
`/usr/bin` when it is there, with only PATH and LC_ALL passed to it.

**Serial numbers and the chain.** Serials are 126 random bits, positive, in 16 bytes. The chain is checked against this
folder's CA only (`-no-CApath -no-CAstore`, strict X.509), so a system-trusted authority cannot make a foreign
certificate look good here. AWS checks the chain against the trust anchor on every sign-in.

**If a key may have been copied, or a lost machine is replaced.** Never turn the old anchor on again. Turn it off, undo
machine identity **with the keys deleted** (`--delete-machine-keys`), then set it up again: that makes a new CA. If the keys
stay, the next setup trusts the same CA, and with it the copy.

**Undo.** It plans exactly what setup added for this computer, found by its name:
1. take its `TidewaterMachineIdentity<id>` statement out of the role's trust, keeping every other statement (refused if
   nothing else would be left);
2. delete the profile;
3. delete the trust anchor.
The role, its permissions and the keys on the machine stay. The keys are deleted only when asked
(`--delete-machine-keys`, a step on the machine shown in the plan), because they cannot be made again the same. Like
setup, the undo is a plan, and nothing changes until it is applied. A session handed out before the undo lasts until
its hour is over.

**Tried live once** (2026-12-22, a sandbox account): AWS accepted the built-in signer, the machine signed in, and the undo
left the role's trust word for word as it was. The names had no id then. The signer and the trust conditions are the same
since; only the names and the statement's Sid gained the id, and that form was tested offline only.

## What the identity steps create in AWS, for a yes

All in the signed-in account. The Roles Anywhere parts are in the settings' first region. Names use `role_name`
(default `tidewater-buckets`).

| What | Name | Made by | Removed by the undo |
|---|---|---|---|
| IAM Roles Anywhere trust anchor (holds this machine's CA certificate, public) | `<role_name>-machine-<id>` | `rolesanywhere:CreateTrustAnchor` (or `UpdateTrustAnchor` when its certificate is not this machine's) | `rolesanywhere:DeleteTrustAnchor` |
| IAM Roles Anywhere profile (hands out only the tool's role, one hour) | `<role_name>-machine-<id>` | `rolesanywhere:CreateProfile` (or `UpdateProfile`) | `rolesanywhere:DeleteProfile` |
| One statement in the trust of the tool's existing role | Sid `TidewaterMachineIdentity<id>` | `iam:UpdateAssumeRolePolicy` (or in `iam:CreateRole` for a new role) | `iam:UpdateAssumeRolePolicy` (only that statement goes) |

Both Roles Anywhere entries carry the tag `ManagedBy = <managed_by>/setup` (`tidewater-buckets/setup` on entries made before). Nothing else is made: no IAM user,
no access key, and no new permission for the role. The role's own permissions are unchanged.

**Permissions the person running setup needs for these steps** (besides what setup already needs):
`rolesanywhere:ListTrustAnchors`, `rolesanywhere:CreateTrustAnchor`, `rolesanywhere:UpdateTrustAnchor`,
`rolesanywhere:ListProfiles`, `rolesanywhere:CreateProfile`, `rolesanywhere:UpdateProfile`,
`rolesanywhere:TagResource` (tags given when making), `iam:GetRole`, `iam:UpdateAssumeRolePolicy`, and `iam:PassRole`
on the tool's role, because a profile names the role. When the trust is nearly full, `iam:GetAccountSummary` reads the
account's limit. For the undo: `rolesanywhere:DeleteProfile`,
`rolesanywhere:DeleteTrustAnchor`. To turn the anchor off: `rolesanywhere:DisableTrustAnchor`.

**What the machine may do afterwards:** `rolesanywhere:CreateSession` with its certificate, which gives it the tool's
role for an hour. That is all. The role's rights stay the tool's: buckets only, never objects.

**Cost:** IAM Roles Anywhere has no charge for trust anchors, profiles or sessions.

**On the machine (no AWS):** `<state_dir>/machine-identity/` holding `ca.key`, `ca.pem`, `machine.key`, `machine.pem`,
`aws-config` (and a lock file), all 0600, the folder 0700.

## Open follow-ups (from the security review; not built)

- **A "new keys" switch**: one step that undoes machine identity with the keys deleted and then runs setup again, so
  a machine whose key may have been copied gets a new CA without doing the two steps by hand.
