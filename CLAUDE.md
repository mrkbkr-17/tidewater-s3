# CLAUDE.md

Rules for coding agents and people working in this repository: Tidewater S3, one of the open Tidewater tools.

## Rules

- **Clean-room work.** Never use, ask for, recall or reproduce any employer's code, data, names, schemas,
  documents or examples. Design from first principles and public AWS reference patterns only.
- **Open tools only.** This repository holds the open tool and nothing else. Its code imports the standard
  library, boto3, the shared toolkit (`tidewater-toolkit`) and itself; `tests/test_standalone.py` keeps it so.
- **Naming.** The tool is Tidewater S3, its command is `tw-s3` and its Python package is `tidewater_s3`.
- **Privacy.** No names of real people, email addresses, account IDs, IP addresses, machine names, home folders or
  links to anyone's private setup, anywhere: code, commits, docs, tests, examples. Examples use made-up values
  (`example-project`, `worker-1`). Commits use a GitHub no-reply address.
- **No secrets.** Never print, log or commit keys, tokens or passwords.
- **Tests are offline**, with made-up data. A change to a real AWS account is plan, preview, yes, apply: it waits
  for the owner's yes to the exact preview. Deletes need their own yes.

## Where things are

- For users: `README.md`, `DEMO.md`, the guides in `docs/`, and `CHANGELOG.md` (what changed for them, under
  Breaking, Added or Fixed in "Unreleased").
- The check before each save: `scripts/check.sh --quick` (it builds, and looks for private names, private details
  and secrets; `git config core.hooksPath hooks` turns the hook on). The full `scripts/check.sh`, with all
  tests, runs before a release.
