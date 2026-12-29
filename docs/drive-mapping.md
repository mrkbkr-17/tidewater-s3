# Open an S3 bucket as a read-only drive

Use File Explorer on Windows or Finder on a Mac to browse a general purpose bucket
and copy files to your computer. The drive needs a connection. Browsing makes S3
requests, and previews can download data. Request, retrieval and transfer charges may apply.

## Choose the role first

Use **your own IAM Identity Center (SSO) sign-in**. Ask the bucket owner which
account and permission set give your role **Read** on the bucket or folder.
The role needs `s3:ListBucket` for the allowed prefix and `s3:GetObject` for its
files. For SSE-KMS files it also needs `kms:Decrypt` on the relevant key.
Tidewater's management role (`tidewater-buckets` by default) cannot read files.

Start with a read-only role and keep `--read-only` on the drive even if your role
can write. A writable mount lets apps change objects directly, outside Tidewater's
plan and review steps. Even a rename can copy and delete objects.

## Sign in on the computer that will show the drive

Install [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
and the official [rclone download](https://rclone.org/downloads/) on your command path.
Use a normal PowerShell window on Windows or Terminal on macOS, in any folder.
Start with a shell free of AWS credentials and rclone overrides so another identity
cannot take precedence.

If you already have the right SSO profile, substitute its name for `example-reader`
throughout. Otherwise, run the [SSO wizard](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html)
once. Use your organization's start URL and SSO region, complete browser sign-in,
then choose the account and permission set above.

```text
aws configure sso --profile example-reader
```

Sign in before mounting. AWS caches temporary session information on disk.
Keep that cache private. No long-lived AWS access keys need to be created,
saved in a file or pasted into rclone.

```text
aws sso login --profile example-reader
```

Check the first level of the bucket. In every rclone command, replace
`example-bucket` and `us-west-2` with the bucket name and **bucket region**.
For folder-only access, replace the bucket name with a path such as
`example-bucket/reports` even for this check. The [S3 backend](https://rclone.org/s3/)
reads the named profile at runtime. No saved rclone remote is needed.

```text
rclone lsf :s3:example-bucket --s3-provider AWS --s3-env-auth --s3-profile example-reader --s3-region us-west-2 --s3-no-check-bucket
```

Expect file and folder names, or no output for an empty folder. Resolve any
errors before mounting.

## Windows

Install [WinFsp](https://winfsp.dev/). In regular PowerShell, from any folder,
choose an unused drive letter. Keep this window open and look under **This PC**
in File Explorer.

```powershell
rclone mount :s3:example-bucket R: --read-only --s3-provider AWS --s3-env-auth --s3-profile example-reader --s3-region us-west-2 --s3-no-check-bucket
```

## Mac

Install [macFUSE](https://macfuse.github.io/) following its setup prompts.
Use the official rclone binary with [mount support](https://rclone.org/commands/rclone_mount/).
In Terminal, from any folder, create a new empty mount point once.

```bash
mkdir "$HOME/ExampleDrive"
```

Mount it from the same Terminal window and leave the window open.
In Finder choose **Go → Home → ExampleDrive**.

```bash
rclone mount :s3:example-bucket "$HOME/ExampleDrive" --read-only --s3-provider AWS --s3-env-auth --s3-profile example-reader --s3-region us-west-2 --s3-no-check-bucket
```

## Check and disconnect

Open a small known file to confirm you can read it. If names appear but opening
fails with AccessDenied, ask the owner to check object access and KMS permissions.
If listing fails, check the profile, bucket region and permitted folder first.

Close files and windows using the drive, then press **Ctrl+C** in the mount
window on either platform. Wait for the prompt to return. If your session
expires, disconnect, repeat the SSO login and listing, then mount again.
