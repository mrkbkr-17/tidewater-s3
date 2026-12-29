# Schemas

One [JSON Schema](https://json-schema.org) file (2020-12) for every document `tw-s3` gives out: each command's `--json`,
each page the console draws and each answer of the service. They are for anyone who reads those documents: a script, a
console, a test. Any JSON Schema tool can read them; keep the folder together, as the files refer to `common.json`.

The files are closed. A key that a file does not name is never sent, a key under `required` is always there, and `null`
comes only where the file says so. The exceptions are said to be open in the file itself: AWS's own structures in a
plan (a call's `parameters`, and `request`, `expected` and `before`, which depend on the action), the `fields` a button
sends back, and the settings lines `setup` proposes.

## Commands

`cli/COMMAND.json` is what `tw-s3 COMMAND --json` prints. When a command is refused or fails it prints
`cli/error.json` instead, the same for every command. What the keys mean:
[docs/json-output.md](../docs/json-output.md).

## Pages

Empty accounts still return the page listed below. All accounts requires organization settings.
Unknown pages and missing buckets return the service error shape (usually 404, 400 for Export).
An unknown member account gives a 422 refusal.

| Address | File |
|---|---|
| `GET /v1/pages/overview` | `pages/overview.json` |
| `GET /v1/pages/overview/charts` | `pages/overview-charts.json` |
| `GET /v1/pages/buckets` | `pages/buckets.json` |
| `GET /v1/pages/accounts` | `pages/accounts.json` |
| `GET /v1/pages/regions` | `pages/regions.json` |
| `GET /v1/pages/tables` | `pages/tables.json` |
| `GET /v1/pages/tips` | `pages/tips.json` |
| `GET /v1/pages/cleanup` | `pages/cleanup.json` |
| `GET /v1/pages/clean-up` | `pages/clean-up.json` |
| `GET /v1/pages/clean-up-rule` | `pages/clean-up-rule.json` |
| `GET /v1/pages/request-metrics` | `pages/request-metrics.json` |
| `GET /v1/pages/check` | `pages/check.json` |
| `GET /v1/pages/zone-id` | `pages/zone-id.json` |
| `GET /v1/pages/buckets/{bucket}` | `pages/bucket.json` |
| `GET /v1/pages/buckets/{bucket}/access` | `pages/bucket-access.json` |
| `GET /v1/pages/buckets/{bucket}/who` | `pages/bucket-who.json` |
| `GET /v1/pages/buckets/{bucket}/storage` | `pages/bucket-storage.json` |
| `GET /v1/pages/buckets/{bucket}/growth` | `pages/bucket-growth.json` |
| `GET /v1/pages/buckets/{bucket}/export` | `pages/bucket-export.json` |
| `GET /v1/pages/buckets/{bucket}/access-points` | `pages/bucket-access-points.json` |
| `GET /v1/pages/buckets/{bucket}/mfa-delete` | `pages/bucket-mfa-delete.json` |
| `GET /v1/pages/buckets/-/choose` | `pages/bucket-choose.json` |
| `GET /v1/pages/buckets/-/choose/{bucket}` | `pages/bucket-cannot.json` |
| `GET /v1/pages/buckets/{bucket}/access-points/{point}` | `pages/access-point.json` |
| `GET /v1/pages/tables/{bucket}` | `pages/table-bucket.json` |
| `GET /v1/forms/{key}`, every form | `pages/form.json` |

## The rest of the service

| Address | File |
|---|---|
| `GET /v1/plugin.json` | `service/plugin.json` |
| `GET /v1/health` | `service/health.json` |
| `GET /v1/status` | `service/status.json` |
| `GET /v1/needs` | `service/needs.json` |
| `GET /v1/needs`, with the console's own header (README, "The service") | `service/needs-alone.json` |
| `POST /v1/needs/{id}/answer` | `service/needs-answer.json` |
| `GET /v1/agents` | `service/agents.json` |
| `GET /v1/unused` | `service/unused.json` |
| `GET /v1/grew` | `service/grew.json` |
| `GET /v1/pages/broke` | `service/broke.json` |
| `GET /v1/catalog` | `service/catalog.json` |
| `GET /v1/tags` | `service/tags.json` |
| `GET /v1/unmanaged` | `service/unmanaged.json` |
| `GET /v1/manage-many`, `POST /v1/manage-many/check` | `service/manage-many.json` |
| `GET /v1/manage-many/list` | `service/manage-many-list.json` |
| `GET /v1/manage-many/notes` | `service/manage-many-notes.json` |
| `GET /v1/pages/manage-many/notes` | `service/manage-many-notes-file.json` |
| `POST /v1/manage-many/form` | `service/manage-many-form.json` |
| `POST /v1/manage-many/plan`, `GET /v1/manage-many/plan/ID`, `POST …/leave-out` | `service/manage-many-plan.json` |
| `GET /v1/manage-many/plan/ID/left-out` | `service/manage-many-left-out.json` |
| `GET` and `POST /v1/manage-many/run`, `POST /v1/manage-many/run/again` | `service/manage-many-run.json` |
| `PUT /v1/manage-many/later` | `service/manage-many-later.json` |
| `POST /v1/setup/connect/certificate`, `template`, `link`, `file`, `parse`, `test`, `save`, `where`, `disconnect`, `pause`, `resume`, `budget` (a packaged install only) | `service/setup-connect.json` |
| `GET /v1/setup/page`, `POST /v1/setup/page/file`, `part`, `parse`, `test`, `save` (a packaged install only) | `service/setup-page.json` |
| `/v1/setup/connect/...` and `/v1/setup/page...`, when the answer is not 200 | `service/setup-connect-refused.json` |
| `GET /v1/groups` | `service/groups.json` |
| `GET /v1/group-people` | `service/group-people.json` |
| `GET /v1/settings` | `service/settings.json` |
| `PUT /v1/settings` | `service/settings-saved.json` |
| `POST /v1/plan` | `service/plan.json` |
| `POST /v1/apply` | `service/apply.json` |
| any address, when the answer is not 200 | `service/error.json` |

`GET /v1/openapi.json` and `tw-s3 openapi` give the OpenAPI document, kept in `openapi.json`; it also describes what to
send.

## Changing a shape

Edit the schema file by hand in the same change as the code. A new command, page or address needs a file of its own.
The tests hold every output any test makes to these files, so a change to one without the other fails and names the
key. A new optional key is safe for readers that follow the contract (they ignore keys they do not know); a key taken
away, renamed or given another kind of value breaks them, and goes under Breaking in the changelog.

Each command's real output also has a snapshot of its shape in `tests/json_snapshots/` (keys and kinds, no values). After
a change made on purpose, make them again with `TW_S3_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_json_snapshots.py` and
read the diff before saving it.
