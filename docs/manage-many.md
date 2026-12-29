# Managing some or all of the buckets you already have

What the console's pages under Settings, Amazon S3 ask of S3. S3 sends the numbers, the names
and the reasons; the console writes the other sentences, as drawn. Texts from S3 are ready to show.

- For admins, while S3 is connected at Manage. At View the first address answers `{"state": "view"}`: draw the first card with only the
  line that says so. Else every address here refuses, GET too: **403** at View or for somebody else, **409** or **503** while S3 is
  off or not set up. `message` says why. Hide the two cards then.
- One bucket ticked: open today's form, `/v1/forms/s3_bucket_adopt?bucket=NAME` (the form answer below gives it as `one`).
- No page here asks AWS about a bucket when it opens (the form may read the list of people again, as today's form does).
  Only Check reads tags, and only the run (and the nightly check) writes.
- The button and link “Choose a bucket” on the Buckets page carry `settings: true`: open Settings, Amazon S3. Their `open` stays
  `/v1/pages/buckets/-/choose`, which goes on working, for a console that doesn't know the key.
- Times are UTC, `2026-12-28T01:05:00Z`. `page` starts at 1; a page past the end answers the last one.
- Sample mode answers all of this from a second made-up account with 300 buckets. Two of them fail on purpose.

| Address | For |
|---|---|
| `GET /v1/manage-many` | the two cards |
| `POST /v1/manage-many/check` | "Look again": the nightly check, now. It answers the two cards |
| `GET /v1/manage-many/list?filter=&q=&page=` | the list, 20 a page |
| `GET /v1/manage-many/notes?q=&page=` | the table "Buckets to know about", 20 a page |
| `GET /v1/pages/manage-many/notes` | that table as a CSV file |
| `POST /v1/manage-many/form` | the form for what was chosen |
| `POST /v1/manage-many/plan` | Check: make the plan |
| `GET /v1/manage-many/plan/ID?q=&page=` | Check: progress, then the plan with 8 buckets a page |
| `GET /v1/manage-many/plan/ID/left-out?q=&page=` | every bucket that is left out, 20 a page |
| `POST /v1/manage-many/plan/ID/leave-out` | "Leave out" beside a bucket |
| `POST /v1/manage-many/run` | the button on Check |
| `GET /v1/manage-many/run` | progress, then the result |
| `POST /v1/manage-many/run/again` | "Try again" |
| `PUT /v1/manage-many/later` | save the second card |

## The two cards

```json
{"state": "ok", "read_at": "2026-12-28T02:30:00Z", "managed": 12, "can_choose": 279, "cannot": 9,
 "check": {"may": true, "running": false},
 "run": {"state": "running", "done": 40, "of": 278, "failed": 0}, "notes": 25,
 "later": {"mode": "choose", "since": null, "answers": null, "may": true, "why": null, "last": null,
           "form": {"kind": "form", "fields": ["as the form below"]}}}
```

- `state`: `ok`; `never` (no check has run yet) or `old` (the kept check has no such list): the numbers are 0 then, and a check fills them;
  `view`: S3 may only look, and nothing else here is filled in.
- `check`: `may`: a check can be started here ("Look again"); `running`: one is on its way. It starts at most once a minute.
- `run`: the last run, or null. `state` as under "The run". With `running`, offer the progress page in place of the buttons.
- `notes`: how many rows "Buckets to know about" has.
- `later.mode`: `choose` (as shipped) or `manage`; then `since` is when it was turned on and `answers` has the saved fields.
  `may` false: it can't be turned on here, and `why` says so. `last`: what the nightly check did last, `{"at", "text"}`, or null.

## The list

`filter`: `off` (can be chosen; the default) or `cant`. `q` looks in the name, the region and the tags of the last check.

```json
{"state": "ok", "filter": "off", "q": "crm", "counts": {"off": 280, "cant": 8},
 "total": 21, "page": 1, "pages": 2, "from": 1, "to": 20,
 "rows": [{"bucket": "crm-exports-2021", "region": "us-east-1", "made": "June 2021"},
          {"bucket": "network-state-files", "region": "us-east-1", "made": "January 2024", "reason": "tool",
           "why": "Another tool manages it: terraform",
           "help": {"title": "Another tool manages this bucket", "line": "Its ManagedBy tag says terraform. …",
                    "steps": ["Leave it with terraform. You don’t have to do anything.", "Or move it: …"]}}]}
```

- `counts` are without the search, `total` is with it ("Choose all 21 that match"). Rows of `off` have no `reason`.
- `reason`: `aws`, `own`, `tool`, `no`, `region`, `old` (access tags of an earlier Tidewater). `help` is there for `tool`, `no`, `region` and `old`.

## Buckets to know about

```json
{"state": "ok", "q": "", "all": 25, "total": 25, "page": 1, "pages": 2, "from": 1, "to": 20,
 "rows": [{"bucket": "sales-photos-2022", "region": "us-east-1", "managed": false, "alone": true,
           "reason": "One of its tags has a value Tidewater can’t use. Its Owner tag is empty. Choose the bucket on its own to change it."},
          {"bucket": "app-logs-2021", "region": "us-east-1", "managed": true,
           "reason": "Owner doesn’t follow the naming rule. Project doesn’t follow the naming rule"},
          {"bucket": "network-state-files", "region": "us-east-1", "managed": false, "reason": "Another tool manages it: terraform"}],
 "file": {"source": "/v1/pages/manage-many/notes", "name": "tidewater-buckets", "whole": true}}
```

- Each bucket once, in this order, by name within each: left out at Check by the last run and not managed since; managed, with an Owner or
  Project that doesn't follow the naming rule; and those that can't be chosen. Nothing of it is stored: a row goes away once it is no longer true.
- `all` is without the search, `total` with it. `q` looks in the name, the region and the reason. `state` as in the list; no rows unless `ok`.
- `alone`: "Choose it on its own" opens the form of one bucket. It is only sent when true.
- The file is `{"kind": "csv", "text", "rows", "after": null, "total", "read_at"}`, always every row, with the headings `Bucket,Region,Managed,Reason`.
  Managed is `Yes` or `No`. A cell that a spreadsheet would run as a formula has a `'` in front.
- Not in it: buckets the nightly check could not manage by itself. The second card's `last` names those.

## What was chosen: `pick`

Send one of these two, everywhere `pick` is asked for:

```json
{"ids": ["crm-exports-2021", "crm-logs-2022"]}
{"all": {"q": "crm"}, "except": ["crm-logs-2022"]}
```

`ids`: at most 1,000 names. `all` with `q` empty is "Manage all"; `except` (at most 1,000) are the ones unticked again.

## The form

Send `{"pick": …}`.

```json
{"count": 280, "all": true, "one": null,
 "form": {"kind": "form", "title": "Manage 280 buckets", "fields": [
   {"key": "owner", "label": "Owner", "kind": "choice", "…": "as in today's one-bucket form"},
   {"key": "project", "…": "allow_other, with other, missing and wrong"},
   {"key": "environment", "…": "choices from the settings"},
   {"key": "tags", "…": "only when the settings ask for other tags: today's tag field"}]}}
```

`one`: with exactly one bucket, `{"bucket": "…", "form": "/v1/forms/s3_bucket_adopt?bucket=…"}`: open that form instead.
**422** `problems.pick`: nothing chosen, or none of them can be chosen any more.

## Check

Send `{"pick": …, "fields": {"owner": "alex-rivera", "project": "older-buckets", "environment": "prod", "tags": […]}}`.
S3 reads the tags of every chosen bucket. It answers after at most a few seconds, finished or not. While `state` is `reading`, ask
`GET /v1/manage-many/plan/ID` each second.

```json
{"plan": "9f2c…", "state": "reading", "read": {"done": 120, "of": 280}}
```

```json
{"plan": "9f2c…", "state": "ready", "read": {"done": 280, "of": 280}, "all": true, "count": 278,
 "tags": [{"key": "Owner", "value": "alex-rivera", "added": 238, "kept": 40},
          {"key": "Project", "value": "older-buckets", "added": 252, "kept": 26},
          {"key": "Environment", "value": "prod", "added": 222, "kept": 56}],
 "own_tags": [{"key": "ManagedBy", "value": "tidewater-s3"}, {"key": "DataSensitivity", "value": "internal"},
              {"key": "RetentionDays", "value": "Never"}, {"key": "Scope", "value": "project"}, {"key": "TwAsFound", "value": "2026-12-28"}],
 "cost": {"from": 2.25, "to": 2.25, "text": "Cost: about $2.25 a month, for reading their sizes."},
 "buckets": {"q": "", "total": 278, "page": 1, "pages": 35, "from": 1, "to": 8, "rows": [
   {"bucket": "app-archive-2021", "region": "us-west-2", "adds": ["Owner", "Environment"], "keeps": [{"key": "Project", "value": "app"}]}]},
 "left_out": {"total": 10, "groups": [
   {"reason": "mine", "why": "You left it out.", "count": 1, "buckets": ["app-logs-2023"]},
   {"reason": "full", "why": "A bucket can have 50 tags. …", "count": 1, "buckets": ["photo-uploads-2021"]}]}}
```

- `tags` also has a row for each other required tag. `adds` empty: "Only Tidewater’s own".
- `left_out`: at most 20 names a group; `…/left-out` has them all, as `{"total", "page", "pages", "from", "to", "rows": [{"bucket", "region", "reason", "why"}]}`.
  With `all` false it has only chosen buckets. Reasons besides the list's: `mine`, `full` (50 tags), `tag` (a tag Tidewater can't work with), `gone`, `unread` (AWS gave no answer).
- `count` 0: every bucket is left out, so there is no button.
- **Leave out**: send `{"bucket": "…"}` to `…/leave-out`. The answer is a **new** plan with a new id; AWS isn't asked. The last bucket can't be left out (422).
- **422** `problems` by field, as in today's form. **404**: no such plan; it was made more than a day ago, or S3 was updated. Make it again.
- `state` `stopped`: the reading was cut short, and `message` says why. Make the plan again.

## The run

Send `{"plan": "9f2c…", "count": 278}`: the id and the number the button showed. The answer is the one of `GET /v1/manage-many/run`.
Sent twice, it starts once. The run goes on when the page is closed.

```json
{"run": "9f2c…", "state": "running", "of": 278, "done": 40, "failed": 0, "message": null}
```

```json
{"run": "9f2c…", "state": "done", "of": 278, "done": 276, "failed": 2, "waiting": 0, "again": 1, "unsure": false, "all": true,
 "message": null, "later": "choose",
 "problems": {"total": 2, "page": 1, "pages": 1, "from": 1, "to": 2, "rows": [
   {"bucket": "crm-reports-2022", "why": "Tidewater doesn’t have permission", "what": "A rule on the bucket doesn’t let it save tags. …", "again": false},
   {"bucket": "app-photos-2021", "why": "AWS didn’t answer in time", "what": "Try again.", "again": true}]},
 "left_out": {"total": 1, "groups": [
   {"reason": "full", "why": "A bucket can have 50 tags. …", "count": 1, "buckets": ["photo-uploads-2021"]}]}}
```

- `state`: `running`, `done`, or `stopped` (S3 was restarted, turned off or set to View half-way; `message` says so). After `stopped`,
  `done` buckets are finished and stay so; the `waiting` ones were not begun, and "Try again" goes on with them.
- `problems`: 20 a page, with `?page=`. `again` beside a bucket: trying again can help. `again` on top: how many "Try again" sends, waiting ones included; 0: no button.
- `unsure` true: for one of them it isn't known whether the tags were saved, so don't say "Nothing changed on them".
- `left_out`: the chosen buckets that Check couldn’t take, in the shape and words of Check's `left_out`. They are not in `of`, `done` or
  `failed`. Not in it: a bucket somebody left out, and one that could never be chosen. "Try again" keeps the same list. A `running` run doesn't
  send it. `total` 0 also when the plan is gone or was made by an older version.
- **Try again**: send `{"run": "9f2c…"}`. Same answer and same run; only failed and waiting buckets are tried, with their tags read anew.
- **409**: another run is going on, or tonight's check is adding tags. **422** `problems.count`: the number isn't the plan's. **404**: no run yet, or no such plan.

## Buckets made later

Send `{"mode": "choose"}`, or `{"mode": "manage", "fields": {…}}` with the fields of the form. The answer is the `later` of the cards.
Turned on, it counts from that moment. `choose` stops it at once, also half-way. **422** `problems` by field, or `problems.mode` where it can't be turned on.

## Any refusal

```json
{"status": "refused", "message": "Pick a project.", "problems": {"project": "Pick a project."}}
```
