# S3's two levels, as the console gets them

For the console’s setup pages. The shape is the console's own (`docs/console-plugins.md`, "The tool's page and its setup in seven steps"); nothing new is asked of it.

1. `GET /v1/setup/page` sends `levels`, from the least to the most: `{"value": "look", "title": "View", "text", "allows", "lead", "list": [{"name", "text"}], "end", "cost"}`, then `{"value": "full", "title": "Manage", "suggested": true, "text", "allows", "lead", "list", "cost"}`. The words are the agreed mockup's.
2. Beside it: `never`: `[{"name", "text"}]` (three, `text` empty) and `aws`: `["paragraph", ...]` (what AWS itself allows). Names have no full stop.
3. Once S3 is on: `"level": "look" | "full"` with `account` and `region_now`. An S3 connected before the levels says `full`.
4. `POST /v1/setup/page/file` takes `{level, region, address, return_key, change}` and gives `{text}`: the setup file of that level. No level, or another word: 422 and `{"error": "Pick what Tidewater may do first."}`. The older word `manage` is taken as `full`.
   The first setup asks `POST /v1/setup/connect/file` instead; it takes the same `level` (left out: `full`) and its answer names the level of the file.
5. `change: true` is "Change what it may do", up or down: the file of the picked level for the stack that is there (same name, same region), to update it with.
6. `POST /v1/setup/page/part` takes `{level, region?}` and gives S3's part of one setup file at that level.
7. `POST /v1/setup/page/parse` takes `{value}` and gives `{account, region, stack, level}`. The value from AWS says the level; it wins over the pick.
8. `test` and `save` take `{value, level}` as before. What is saved is the value's level, never the pick's.
9. At `look` every request that changes something in AWS is a 403 with `{"error": "Tidewater may only view your buckets. To change that, choose “Change what it may do” in Settings > Amazon S3."}`, and pages and forms come without their change buttons.
10. Each level says its price in `cost`, one line, such as “Cost: about 1 cent a month for each bucket.”.
