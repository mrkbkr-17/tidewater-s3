# Tidewater S3: the demo

What `examples/demo.sh` shows, as it printed on 2026-12-23 (version 0.8.0). It needs no AWS account:
every step is offline, in a temporary folder it removes at the end. Run it yourself with
`examples/demo.sh` (or `TW_S3="$PWD/.venv/bin/tw-s3" examples/demo.sh` from a working copy, after `uv sync`).

```text
# 1. Which regions, and what each can make (no KMS key yet: confidential is not offered)

$ tw-s3 regions
us-east-1 (default)
  KMS key: none
  access logs: off (no log bucket named)
  can make: public, internal
eu-west-1
  KMS key: none
  access logs: off (no log bucket named)
  can make: public, internal

# 2. Plan a bucket without AWS: what it does, saved as a sealed plan file

$ tw-s3 new --offline --owner sales --project crm --description Nightly CRM exports --environment dev --sensitivity internal --code a7f3 --retention standard --layout lake --plan-file plan.json
New bucket: crm-dev-use1-a7f3 (region us-east-1)

  Files are deleted 1 year after you add them. S3 does this by itself.
  In the folder landing/ they are deleted after 30 days.
  If you replace or delete a file, the old copy is kept for 7 days, so you can get it back.
  Private: it can't be made public, and only encrypted connections are accepted.
  Files are encrypted by S3.
  Files no one opens move to cheaper storage by themselves.
  No record of who used it is kept: no log bucket is set up in this region.
  An empty bucket costs nothing. You pay for what you store in it.

Nothing has been made yet. The plan is saved in plan.json. To make it: tw-s3 apply plan.json
To see every step and the exact AWS calls, add --details.

# 3. A plan file changed by hand is refused before anything reaches AWS

$ tw-s3 apply plan.json
Error (plan): plan.json: the plan file was changed after it was made (checksum does not match); make it again

# 4. A request that breaks a rule is refused, with the reason per field

$ tw-s3 new --offline --owner Sales! --project crm --environment dev --sensitivity confidential --retention 9999
Refused: owner: use 2 to 20 lowercase letters, digits and single hyphens, starting with a letter
Refused: retention_days: give a whole number from 1 to 3650

# 5. What the tool needs in an account: its narrow role, a key per region (dry run)

$ tw-s3 setup --offline --kms
Setup preview

This makes:
  - The role tidewater-buckets. The tool works as this role instead of with all your own permissions. Free.
  - An encryption key in us-east-1, named alias/tidewater-buckets, for buckets marked confidential or restricted. About $1 a month.
  - An encryption key in eu-west-1, named alias/tidewater-buckets, for buckets marked confidential or restricted. About $1 a month.

What the role tidewater-buckets may do:
  - Make buckets, change their settings (when S3 deletes files, too) and delete empty ones
  - Read their settings, sizes and history of changes
  - Set up what you turn on for a bucket: backups, copies, access points, table buckets
  - See the names of the account's private networks (VPCs), never change them
  - See the names of the roles and users in the account, never change them
  - Read each user's, group's and role's permissions and the rules of the account's encryption keys, to show who can open a bucket; never change them

What it can never do:
  - Read, add, change or delete your files itself
  - Read or change the data in your tables

To undo it later: tw-s3 uninstall lists every part and how to remove it.

To see the exact AWS calls (8), add --details.

Dry run: nothing was changed. Add --apply to make it.
It then prints the lines for your settings file.

# 6. Plugging into the free console (dry run; no console runs here)

$ tw-s3 install --console-url http://127.0.0.1:9
Console: http://127.0.0.1:9
  token file (dry run): make console.token (a random secret, owner-only)
  console (dry run): no console answers at http://127.0.0.1:9; start it with: tidewater-console start
  plug-in file (dry run): write it once the console answers
Dry run: nothing changed. Add --apply to do this.
Tag rules: would start tags.toml with Owner required (every Tidewater tool reads it; the console's Settings > Tags page edits it).

The console reaches the tool at http://127.0.0.1:21199: keep `tw-s3 serve` running.
Add --dir DIR to write a systemd unit (buckets-serve.service) that keeps it running, and the nightly check's timer (buckets-check.timer).

# 7. The /v1/ service a console draws its pages from (open mode: this machine only)

$ curl -s http://127.0.0.1:21199/v1/health
{
  "status": "up",
  "contract": "v1"
}

$ curl -s http://127.0.0.1:21199/v1/plugin.json | head -c 300
{
  "contract": "v1",
  "id": "buckets",
  "name": "S3 buckets",
  "version": "0.8.0",
  "base_url": "http://127.0.0.1:21199",
  "section": {
    "label": "Amazon S3",
    "group": "AWS"
  },
  "openapi": "/v1/openapi.json",
  "tabs": [
    {
      "key": "buckets-overview",
      "label": "Overview ...

# 8. The nightly check, as a systemd user timer (written out, never installed for you)

$ tw-s3 schedule
--- buckets-check.service
[Unit]
Description=Tidewater S3 nightly check

[Service]
Type=oneshot
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
SuccessExitStatus=3
ExecStart=/usr/bin/env tw-s3 check --save --json
--- buckets-check.timer
[Unit]
Description=Tidewater S3 nightly check (daily)

[Timer]
OnCalendar=*-*-* 02:30:00
Persistent=true
RandomizedDelaySec=600

[Install]
WantedBy=timers.target
Nothing written (add --dir DIR to write the files).
To install them (nothing here installs anything), in the folder with the files:
  mkdir -p ~/.config/systemd/user
  cp buckets-check.service buckets-check.timer ~/.config/systemd/user/
  systemctl --user daemon-reload
  systemctl --user enable --now buckets-check.timer
```
