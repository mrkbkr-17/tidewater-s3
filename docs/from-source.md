# Tidewater S3 from the source

For people who work on the code, and for macOS (Windows is not supported yet), with a copy of this repository or a release's image file.
This file is not part of the package: the package's README (`README.md`) covers installing with apt, and everything
after the install is the same either way.

## Install from source

For macOS and for changing the code. Windows is not supported yet. You prepare the machine (once), get the code and install the command.
After that, [First steps](../README.md#first-steps-after-installing) explains the AWS side.

### Linux

Sign in as your regular user, one that may use `sudo`. Only the two `apt-get` commands need it: run everything else
without `sudo`. Start in your home folder:

```bash
cd ~
```

Refresh the package list:

```bash
sudo apt-get update
```

Install curl, Git and trusted certificates:

```bash
sudo apt-get install -y --no-install-recommends ca-certificates curl git
```

Still in your home folder, download [uv's installer](https://docs.astral.sh/uv/getting-started/installation/):

```bash
curl -LsSf https://astral.sh/uv/install.sh -o uv-install.sh
```

Run it:

```bash
sh uv-install.sh
```

Make this terminal find uv (new terminals find it by themselves):

```bash
. "$HOME/.local/bin/env"
```

Go on with [Get the code](#get-the-code).

### macOS

In Terminal, with [Homebrew](https://brew.sh/), from any folder:

```bash
brew install git uv
```

Go on with [Get the code](#get-the-code).

### Windows

Windows is not supported yet: `tw-s3` has not passed a test run on Windows. Use Linux or macOS for now.

### Get the code

Make a folder for it in your home folder (skip this if you already have one):

```
mkdir ~/projects
```

Go into it:

```
cd ~/projects
```

> **Only while the repositories are private (temporary):** on GitHub, make an
> [access token](https://github.com/settings/personal-access-tokens/new) for `tidewater-s3` and `tidewater-toolkit`
> with "Contents: read-only". On Linux and macOS, run this before the clone, so Git remembers the token in memory for
> 8 hours (the install step needs it too and cannot ask for it):
>
> ```
> git config --global credential.helper 'cache --timeout=28800'
> ```
>
> When the clone asks, give your GitHub user name, and the token as the password.

Copy the code. This makes the folder `~/projects/tidewater-s3`:

```
git clone https://github.com/mrkbkr-17/tidewater-s3.git
```

### Install the CLI

Go into the folder the clone made:

```
cd ~/projects/tidewater-s3
```

Install the command from there (the dot at the end means "this folder"):

<!-- fresh-install: s3-install -->
```
uv tool install -c constraints.txt .
```

From now on `tw-s3` works in any folder. Check it:

```
tw-s3 --version
```

If the terminal says it can't find `tw-s3`, open a new terminal and try again.

Preview setup offline, from any folder (nothing is asked of AWS and nothing is made):

```
tw-s3 setup --offline
```

**The tool is installed.** Go on with [First steps after installing](../README.md#first-steps-after-installing).

(uv fetches the shared kit, `tidewater-toolkit`, from its repository. `constraints.txt` names the versions this
release works with, 0.7.1 up to but not including 0.8, and the install stops if the repository has moved past them.)

## Upgrade an install from source

Read the changelog (`CHANGELOG.md`) for every version you will cross, then:

Keep your old checkout and back up your settings and state folder, including undo notes. Stop any running
`tw-s3 serve` before replacing it. From the root of a separate checkout of the version you want, run

    uv tool install --force -c constraints.txt .

Check `tw-s3 --version`. If the new version includes `tw-s3 doctor`, run `tw-s3 doctor --offline` to check
local settings before restarting the service.
To go back, use the previous checkout and its matching toolkit. For 0.6.0, which has no constraints file,
run `uv tool install --force .` there. For versions with constraints, repeat the command above. Restore the previous
settings. Keep any new undo notes.

Then follow "After an upgrade" in the README. To remove an install from source, `tw-s3 uninstall` lists every part;
the program itself goes with `uv tool uninstall tidewater-s3` (README, "Uninstall").

## Install from the console (release image)

Each release (tag `vX.Y.Z`) attaches `tw-s3-X.Y.Z-image.tar` (a `docker save` archive of image
`tw-s3:X.Y.Z`), its `.sha256`, and `install-block.json`: the `install` block the console's tools
list needs for its Install button (tidewater-console, `docs/install.md`), written by
`scripts/install_block.py`, which refuses a block the tools list would refuse, then reads it back.
Before a release's block goes in the tools list, `python3 scripts/install_block.py --check install-block.json X.Y.Z`
says it is good or names what is wrong (a missing file, bad JSON, a missing or wrong part, another release).
The console's host helper downloads the archive, checks the checksum, and runs the image:

- `setup plan` / `setup apply` (admin's short-lived AWS credentials on standard input): the narrow
  role, and a runner IAM user whose one permission is switching to that role, with one access key.
  The key is kept only in the tool's data folder (`/data/aws/credentials`, owner-only); the first
  apply also writes `/data/settings.toml` (role and region), which you may edit like any settings file.
- `serve`: the `/v1/` service on port 8080, signed in with the runner's key and switched to the role.

The container starts as root only to switch to the owner of `/data`. Build it yourself with
`scripts/build-image.sh` (it needs Docker and `uv`). Not in the image yet: the nightly check, and
the optional parts of setup (`--kms`, `--log-buckets`, `--backups`, `--block-public-access`); run
those with the `tw-s3` command. To remove the tool from AWS, `tw-s3 uninstall` lists the role, the runner user and the rest (README, "Uninstall").

### Upgrade a tool the console installed

**Settings > Updates** shows release sets, versions of the console and tools tested together. The first set is
still pending. With a set and its images in a local folder, preview the update on the console host as the Docker
user. Replace `release-folder` with that folder's path.

    tidewater-console update --from release-folder

Check that S3 is included. For a tool listed as manually installed, follow its own install method.
To apply the reviewed plan, run

    tidewater-console update --from release-folder --apply

The updater backs up settings and rolls back if the services fail their checks. To go back later, preview
with `tidewater-console rollback`, then repeat with `--apply` to restore the previous set and settings.

Then follow "After an upgrade" in the README.

## The offline demo

```
examples/demo.sh
```

It plans a bucket offline, shows a hand-edited plan being refused and a bad request refused per
field, previews `setup` and `install`, runs the `/v1/` service for a moment, and prints the nightly
timer. [DEMO.md](../DEMO.md) is what it printed.

## Check before each save

```
scripts/check.sh --quick
```

Checks in seconds that the package compiles and loads, then looks through every file git
would save for private details (account IDs other than AWS's examples, email addresses, access key
IDs, private network addresses) and secrets (private keys, AWS secret keys and session tokens,
GitHub, Slack and API tokens, passwords in the text). It says where, never the value. To run it
before every save in a working copy of this repository: `git config core.hooksPath hooks`.

Before a release, and in CI, the full check runs the offline tests too (botocore's Stubber; nothing reaches AWS):

```
scripts/check.sh
```

The pages are also tested in the real console with a real browser, in sample mode: every page, tab, form and button.
That takes about 3 minutes and needs the console (fetched the first time, if you can read its repository) and Docker or
Playwright's browser:

```
scripts/console-e2e.sh
```

The tests also hold the standalone rule: the package imports only the standard library, boto3 and
the kit, and a test fails if it ever leans on anything outside them.

## CI and releases

On release branches, every Monday on main and by hand, CI runs the full check on Linux with Python
3.11, 3.12, 3.13 and 3.14. macOS and Windows runners install the CLI, check its version,
replay the offline demo and exercise a clean wheel in sample mode on Python 3.12. The Windows run does not pass yet,
which is why Windows is not supported yet.
A save to main or a pull request starts no run, because GitHub charges for each minute.

Package publication is **off**. After separate consent, both repositories must be
public and the toolkit must be on PyPI first. The release workflow requires
`RELEASE_ENABLED` set to `true` and a pushed tag matching the package version
(`vX.Y.Z`). It checks the project, builds without source overrides, installs the
wheel against the index and verifies the CLI before using PyPI trusted publishing.

`.github/workflows/image-release.yml` runs on a version tag:
it builds the release image with `scripts/build-image.sh` and attaches it to a GitHub release, which is
as private as the repository.
