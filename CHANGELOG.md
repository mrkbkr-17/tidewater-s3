# Changelog

Tidewater S3 (called Tidewater Buckets up to 0.4.0). Versions follow [semantic versioning](https://semver.org); before
1.0 a minor version may change how things work. 0.6.0 is the first release (a private GitHub release with the
container image).

## Unreleased

### Breaking

- **People are shown and saved by their sign-in name.** Every page and `tw-s3 owners` show a person as `Ana Ruiz (ana.r)`, so two
  people with one name can be told apart, and a new Owner tag says `ana-r`, from the sign-in name. A sign-in name that is an
  email address shows the part before the @, or all of it when two people share that part. Buckets that have an owner keep it.
  With the Owner list on, Tidewater now keeps sign-in names too, in a file only its own user can read.
- **On New bucket, Owner is a main field, right under Project**, and starts with you.
- **Security: S3 in the console is only for the console's admins.** Before, anyone who could sign in to the console could plan
  and make changes, even someone in none of its groups. Now an admin may do everything in S3, and everybody else is refused, reads
  too. There is no role that only looks, or that changes buckets but not the
  settings. **The setting `change_roles` is gone**: a settings file that has it still loads, and `tw-s3 settings --upgrade` tidies it.
  **S3 needs a console where only admins open the tools** (`tidewater-console-tools` 5); apt does not install S3 beside an older
  one. `tw-s3` on the command line, `--open` and the nightly check work as before.
- **Access levels are Read, Write, Read/write and Admin, and they work as on a file system.** Read lists, opens and
  downloads files. Write adds, changes and deletes them without opening them. Read/write does both. Admin is Read/write
  plus the bucket's everyday settings, as before. Every kind of grantee gets the same, so for a role or a single user
  two things are new: Read and Read/write now show the file names (only in the grant's folder, when it has one), and
  Write and Read/write can now delete files. A deleted or changed file keeps its old version for as long as the bucket's
  clean-up rule says (7 days unless you changed it), then it is gone for good; where versioning is paused or off, a delete is
  final. The plan says which, with the bucket's own number. No level can delete a version directly; an Admin can change the
  rules that clean up old versions. The pages said "Read: open files", "Add files", "Read and add files" and "Read+write" before; Add access
  now offers Write too, and the line under the choice says what the picked level allows.
  **Access given before this update does not change.** It is listed as "Write, can't delete" or "Read/write, can't
  delete" where it cannot delete, and as "Read, can't list" where a role or single user cannot see the file names. It is
  checked and removed as before, and stays as it is when other access on the bucket changes. To move one to today's
  meaning, give the same level again: the plan says what it replaces. `tw-s3 grant` and `tw-s3 revoke` still take
  `read`, `write` and `read-write`.
- **The names from before 0.5.0 are gone:** the `buckets` command (use `tw-s3`), `import tidewater_buckets` (use
  `tidewater_s3`), and the variables `BUCKETS_SETTINGS` and `BUCKETS_*` (use `TW_S3_SETTINGS` and `TW_S3_*`), which are
  no longer read. Plan files made by 0.4 still work, and names in AWS and on disk stay as they are.
- **A new level replaces the old one for everybody.** Before, only a person had one level per folder; a role, single user,
  account or group given Read kept an earlier Read/write beside it, unsaid. Now the new level takes the old one's place, higher
  or lower, on the bucket and on an access point, and the plan says what it replaces. To keep both, pick "Keep both" on the form or add
  `--keep-both` to `tw-s3 grant`; the plan then says what the other one still allows. Access in other folders is not
  touched, and the plan names it when it allows more.
- **Connect AWS has one way left: the setup file you upload.** The filled-in link is gone, and so are the earlier setup
  steps "Connect AWS" and "AWS changes", which asked for your own AWS sign-in. A settings file with `connect_template_url`
  still loads; the setting does nothing.
- **`--json` now shows the words `r`, `w` and `rw` for a grant's mode**, for access given from now on.
- **`import tidewater_s3.s3compat` is gone**, the engine for other companies' S3 storage: use `tidewater_toolkit.s3compat`.
  The setting `endpoint_url` works as before.
- **New buckets keep their files until you delete them.** Before, a new bucket deleted each file after a year unless you
  said otherwise. `--retention` is now optional on `tw-s3 new`, and `never` is a choice in the command and on the pages.
  Existing buckets keep their rules. To ask for a number of days on every new bucket, set `never_delete = false`; to
  start with one, set `default_retention`. Log buckets still delete their logs after a year.
- **The S3 Dashboard has one look.** The two earlier ones are gone, with their two switches in Settings, Amazon S3. A
  settings file with `overview_d` or `overview_needs_you` still loads; both do nothing.
- **Plans show the exact AWS calls only with `--details`.** `tw-s3 setup` and `tw-s3 new` now fit on one short screen in
  plain words: what is made, what it costs, and what the tool may do and can never do. `--json` and saved plan files
  are unchanged.
- **The bucket forms ask Encryption, with two answers, where they asked Sensitivity.** New bucket, New table bucket and
  a bucket's Change settings now offer "Standard encryption" (picked at the start) and "Your own encryption key", with
  the line "The bucket is never open to the internet, whichever you pick." The four sensitivity words are no longer
  picked on these pages. Underneath nothing changed: Standard saves the sensitivity `internal` and your own key saves
  `confidential` (or what `default_sensitivity` names, when it is of that kind), so the tag, the key rule and
  `network_default` work as before. Buckets tagged `public` or `restricted` keep their tag; on Change settings you can
  move a bucket to your own key, not back. With `kms_everywhere` on, only your own key is offered. A bucket's page and a
  table bucket's page say Encryption in the same two phrases. The command line, the lists and their filters, and
  Settings still say sensitivity.

- **Scripts can stop working: deleting files or earlier versions sooner needs the bucket's name typed back.** Before, a plan that
  keeps files or earlier versions for fewer days, or starts to delete them, was made with one press. Now the page asks for the
  name, and a script that applies such a plan must give `--confirm NAME`. Without it the command stops with exit code 1 and
  changes nothing.
  Before: `tw-s3 change crm-prod-use1-k3x9 --retention 30 --apply`. Now:
  `tw-s3 change crm-prod-use1-k3x9 --retention 30 --apply --confirm crm-prod-use1-k3x9`.
  **When it is needed:** in `tw-s3 change`, `storage`, `adopt` (which takes `--confirm` from now on), `undo` and `apply FILE`,
  when the plan shortens the days for files, for one folder or for earlier versions, or deletes files or earlier versions that
  nothing deleted before. A plan file saved before this update asks too, and so does Repair. Keeping them longer, and a new
  bucket, ask nothing new. `tw-s3 check --fix-plan --plan-dir DIR` writes the `--confirm` into the command it shows.
- **Needs tidewater-toolkit 0.9.5 or a later 0.9 version.** Installing the tool brings the right one; only a machine that keeps its
  own copy of the toolkit has something to do.

### Added

- The licence is now the Functional Source License (FSL-1.1-ALv2).
- **Manage some or all of the buckets you already have, from Settings, Amazon S3**, with a console that has these pages. You pick
  buckets from a list with a search in name, region and tags, or take them all, and answer owner, project and environment once. Check
  shows the tags each bucket gets and which buckets are left out and why. Only tags are added, a tag that is there always stays, and
  each bucket's tags are read again right before they are saved. The work goes on when you close the page; after a restart it says what
  is done, and "Try again" does the rest. The result also says which of the buckets you chose were left out at Check, and why.
  No new permission.
- **Buckets to know about**, for a console that shows this table under Settings, Amazon S3: the buckets the last run left out, the managed
  ones whose Owner or Project doesn't follow the naming rule, and those that can't be chosen, each with the reason. You can search it, and
  download it as a CSV file.
- **A bucket you already have may keep an owner or project like "Data team".** Before, such a bucket was left out, and the nightly
  check asked you to change its owner. New buckets, and a new owner you pick, still need a short name like `data-team`.
- **Tidewater can manage new buckets by itself, if you turn it on.** It is off unless you do. After the nightly check it adds your tags
  to buckets made after you turned it on, and says which. Turning it off, or disconnecting from AWS, stops it.
- **The list of changes and the undo notes keep more**: managing many buckets doesn't push the other changes out of them.
- **You can see what S3 does before you install it.** The package brings the texts and three pictures for a page in the console:
  every feature, and the level it needs. It needs a console that shows this page.
- **At the level View, S3 shows every bucket in the account**, not only those Tidewater manages: size, cost, settings, who can open
  it and its changes. Sizes are read once a day. That includes a high-speed bucket (S3 Express One Zone) that Tidewater did not
  make. For this the role may read the policy, encryption and clean-up rules of every high-speed bucket in the account. With an S3 that
  is connected already, update its stack with the new setup file first; until then such a bucket says "Could not be read at the last check".
- **S3 has a second level, View, which can change nothing.** In the setup you pick View or Manage. View's role in AWS only reads:
  buckets and their settings, sizes, costs, the history of changes, and who can open a bucket. Its pages have no button or form that
  changes something, and the service refuses such a request. Its stack makes no key. Manage is what S3 has always had, and nothing
  changes for an S3 that is connected already. Going from one level to the other is an update of the same stack; a key that is there
  stays, and goes on costing about $1 a month. Size, costs and safety show only for buckets Tidewater manages, so an S3 that starts at
  View shows the other buckets by name and region.
- **Add namespaces has a calmer form and a page to check it.** The form says which namespaces the table bucket has, and each mistake has
  its own sentence with the name to change. A name written twice, or one that is there already, is now refused in the console;
  `tw-s3 tables namespace` still skips those. The button is called Add namespaces. No new permission.
- **Settings > Naming can show how access points are named**, with a console that knows the row "S3 access points". It shows your own
  `access_point_pattern` when you set one.
- **New table bucket works like New bucket.** The name is suggested from the project and environment, and you can edit it. Project and
  your tags are asked as on New bucket, from the same list with the same required tags, and saved on the table bucket. Storage,
  clean-up of unused files, namespaces and Athena are under Advanced settings, and the check page says in plain words what will be made.
  `tw-s3 tables new` takes `--project`, `--tag` and `--code`; with `--project` you can leave the name out. **It now asks for the tags
  your settings require**, as `tw-s3 new` does. Table buckets you have stay as they are. No new permission.
- **New access points are named by project and environment**, like `crm-dev-loader`, in place of the owner's name, which was wrong as
  soon as the owner changed. A personal bucket's points start with its owner and environment. A bucket without a project or
  environment goes on with the owner's name. Access points you already have keep their names and work as before, everywhere. If you
  set `access_point_pattern` yourself, it stays; it can now hold `{project}` too. Want the old names back? Set
  `access_point_pattern = "{owner}-{point}"`.
- **New access point has a calmer form and a page to check it.** It asks who or what it is for, the folder and what it allows. The
  network is under Advanced settings. The page after it says in plain words who can use it, what it reaches and what can't be changed
  later. The full name follows your typing with a console that knows how; an older one shows how the name starts. No new permission.
- **New bucket: the row "More options" is now called "Advanced settings", and says what is in it**: "Bucket kind, automatic deletion,
  description and folders". Once you change something in it, the row says what you chose, as before. The line needs a console that
  knows it; an older one shows the new name and the answers, as it did. What a bucket gets is unchanged. No new permission.
- **One setup file for all tools.** With a console that makes it, S3 is set up together with your other tools: one file, one visit to AWS and
  one stack, named `tidewater`. S3's role, its permissions and its key are the same as in S3's own file. If S3 is connected already, it
  keeps its own stack. `tw-s3 uninstall` says when a stack holds all your tools, because deleting that one disconnects every tool.
- **S3's forms use the one list of tags in Settings, Tags.** New bucket takes its environments, projects and tags from it, and
  Change shows every tag a bucket has. What is on a bucket already stays, on the list or not. `tw-s3 new`, `tw-s3 change` and the
  service's own address check the same rules and refuse in the same words. On a computer with no list, S3's own settings
  count as before.
- **Settings, Amazon S3 no longer has its own Tags section or its lists of environments and sensitivities.** One line there says that
  tags and environments are in Settings, Tags. What you had set still counts, and the console can take your environments and tags
  onto the list. Cost allocation tags are now under Numbers and costs. The quick picks project, env, owner and cost-center are gone.
- **You can manage a bucket you already have with only its tags.** Its settings, access and files stay as they are. Until you
  choose to bring its settings under your rules, Tidewater refuses every change that would touch more than you asked for, and the
  check counts those settings without calling them wrong. On the command line: `tw-s3 adopt NAME --only-tags`.
- **Choose a bucket you already have, on the Buckets page.** "Which bucket?" lists the buckets in your account that Tidewater doesn't
  manage, with a search. When one can't be managed, its page says why and what you can do. The form fills in what the bucket's own tags
  say, then asks what may change: only its tags, or its settings too. You see every change before anything happens. Tidewater's own log
  buckets are not in the list.
- **You can stop managing a bucket.** Only Tidewater's own tags are removed: the bucket, its files, its settings and your tags stay in
  AWS, and you can choose the bucket again later. Remove the access given with Tidewater first. The plan says what AWS goes on
  deleting by the bucket's own cleanup rules, and what stays on and can still cost money. On the bucket's page: **Stop managing**;
  on the command line: `tw-s3 stop-managing NAME`.
- **What S3 makes is now marked `ManagedBy = tidewater-s3`**, as each Tidewater tool marks its own; it was `tidewater-buckets`.
  Buckets with the earlier mark work as before and keep it: nothing is tagged again. The new setup file changes only this
  value: high-speed buckets and upload scans may have either mark, and the role gets no new permission. **Until you update your
  stack with it, S3 goes on using the earlier mark**, so nothing stops working; after the update the nightly check
  notices, or the next bucket you make (docs/connect-aws.md, "Updating the stack of a connected install").
- **The steps you do on AWS's own pages are in one format**, in a console that draws it: the AWS account on top, one action a step,
  the button inside its step, and what happens next. "Find the zone ID in AWS", for a high-speed bucket, now has a button that
  opens the right page in the bucket's region. A console that does not draw them yet shows the same help as before.
- **A bucket with MFA delete on has "Turn off MFA delete" on its page**, with the whole command to paste and "Check it now". Your
  AWS account's number is filled in for an admin of S3 only.
- **Disconnect also deletes what S3 read from AWS and kept on this computer**: the names, sizes, costs and settings of your buckets,
  check results, the names of people and groups, and the numbers behind the charts, so the charts start again when you connect
  again. The history of changes made with Tidewater, what undo needs and your settings stay. Turn off for now deletes nothing, and
  nothing is deleted in AWS.
- **The installed service runs as a user of its own, `tidewater-s3`**, not as the console's. Its key for AWS and all it keeps are closed
  to the console and to the other tools, and it can't open theirs. An update moves what is there, the connection to AWS too, before the
  service starts; nothing has to be set up again. Commands for the service's user are now `sudo -u tidewater-s3 tw-s3 ...`. It needs a
  console that can carry such a tool (`tidewater-console-tools` 4). To go back to an earlier package, purge first: that deletes S3's
  settings and its connection on this computer. No permission changed, and no new call to AWS.
- **A stack of S3's own is now named `tidewater-s3`**, like the stacks of the other tools. A computer that is connected
  already keeps its stack, `tidewater`, and the pages and `tw-s3 uninstall` go on naming that one. To connect again, delete the
  old stack first: both hold the role `tidewater-buckets`, so AWS refuses the new one while the old one is there.
- **One word for one thing.** Pages, plans, settings and help say "earlier versions" (it was "old versions") and "no longer matches
  your rules" (it was "not as set up"). Commands, their options, saved settings and what stands in Recent activity already are
  unchanged. A script that looks for the old words in what `tw-s3` prints needs the new ones; the names in `--json` stay.
- **The Overview starts with what is wrong.** What needs you comes first (with a console that can draw it there), then four numbers:
  total size, likely cost this month, possible saving, and what is shared outside this account. Below them: Size and cost,
  Requests, and Checks and activity. When nothing is wrong it says that every health check passed, and when. A malware scan is
  now a health check, and a saving tip no longer counts as a failed one. Every chart and button is still there. The tile
  Downloaded, which never had a number, is gone. Some words are plainer, such as "Earlier versions" and "Clean-up rule".
  The total size stands once, at the top, with a console that can draw the chart without its number.
- **A threat found by a malware scan is under Needs you, in red.** "See what to do" offers one plan that blocks marked files in every
  bucket with malware scanning on: while a file is marked, no one can open or download it. Who can change its tags can remove the mark. If one bucket fails, the answer names it and the next plan
  holds only the rest. An admin can turn it off again there, or on a bucket's page. Only an admin may start either plan.
- **The console's search finds S3's tasks and settings by everyday words.** Seven tasks, such as "Find old files to delete" and "Set a
  size limit for a bucket", each open a page or form that was there already. Every S3 tab and setting is also found by other words,
  such as "quota" for the size limit. The setting "Own encryption key for" is now called "Own encryption key for these
  sensitivities"; it works as before. No new permission. It needs a console whose search shows tasks; an older one searches as before.
  While S3 is not connected, or off for now, the search has only "New bucket", for admins: it opens S3's setup, or the page with
  Connect again. Once S3 is connected, all seven are back without a restart.
- **A calmer New bucket form.** What your settings still ask for comes first, then the name, project, environment, encryption, storage
  tiering and tags. Owner, data protection and the rest are already set for you, each in one line with Change. Each box says what is
  missing or how to fix it, in the same words when S3 refuses it. Storage tiering says what each choice does; "Your own encryption
  key" is grey while no region has one; a "?" beside Encryption and Data center has the steps to set it up or find it. Folders take a
  comma between them. Object lock has short names, with what the picked mode means under them. What a bucket gets is unchanged. No new permission. It needs a console that knows the new layout; an older one
  shows the same questions in its own layout. The closed rows say "files kept until you delete them" or "files deleted after 30 days",
  and "Lock days are missing" when a lock needs its days.
- **The plan of a new bucket starts with what is good to know**: when files are deleted, how long old copies are kept, what a lock or
  an archive means, and any limit of your network. Everything you chose and the technical details are in two closed rows under it. The
  days are read from the plan itself, and no note is dropped. Compliance mode has a warning over the box for the name. No new
  permission. It needs the same newer console; an older one shows the plan as before, with the cost of an empty bucket.
- **S3 says when a backup failed.** When the nightly check finds something that stops S3 from copying a bucket's files to another
  bucket, Needs you says so, with the cause and what to do, and "A backup failed" can be picked in the console as worth a message.
  It goes away once a check finds that S3 can copy again. Backups made by AWS Backup are not looked at: that needs a permission S3
  does not have. No new permission.
- **What broke, for the console's Weekly summary.** `GET /v1/pages/broke` gives what broke in the last 7 days, from when to when and
  why: Tidewater could not sign in to AWS, S3 could not use a bucket's encryption key, or files were not copied. It is noted
  from the first check after this update. Each thing under Needs you says since when, where that is known. AWS is asked nothing
  new, and no new permission is needed. A console that does not read it yet shows nothing new.
- **On Home, each thing S3 needs you for has a button that says what it opens**, such as "See the repair plan" or "Change the size
  limit". What does not work now, a failed sign-in to AWS or an encryption key S3 cannot use, is red and stands first. The S3 card
  shows the monthly cost and the possible saving before the number of buckets. No new permission. It needs a console whose
  Home shows problems first; an older one shows the list as before, and the same small figures in the new order.
- **Clean up says which buckets grew most, and why.** A card under the list has the three that grew most in 30 or 90 days, and
  opens them all with a search and a filter for each reason: new files, bigger files, old versions, unfinished uploads, or files that
  moved to a dearer storage class. **See why** on a bucket shows its size, price and files over time, what is behind the growth, what
  helps, and what S3 cannot tell. It uses the numbers S3 reads every night already, so no new permission. The reason needs
  the numbers of both days: after this update it shows once 30 nights are kept, and until then the card says it is not known yet.
- **The console can tell you when S3 needs you, also while no page is open.** Everything S3 puts under Needs you now has one of
  nine kinds, such as "A bucket is open to everyone" or "A bucket is over its size limit", so you can pick in the console which
  are worth a message. S3 sends nothing itself, and AWS is not asked for it: it comes from the last check. The console reads it
  with a header that opens nothing else. No new permission. It needs a console that can send messages.
- **A new tab, Clean up: what you pay for but may not need.** One list, the highest monthly price first: old versions and
  unfinished uploads that stay longer than your rule for every bucket, buckets no one opened for 90 days, and empty buckets. Each
  row says what it costs and what would happen, and opens a plan; nothing changes before you say yes. A bucket can be kept on
  purpose, and what S3 is clearing now can be stopped. A card under the list has the rule that keeps it clean, and opens the
  buckets that do not have it, with a search and filters of its own; when the nightly check could not read every bucket,
  Check again there runs it at once.
  No new permission. `tw-s3 check --json` has `upload_days` for a bucket with its own days for unfinished uploads.
- **The service has a memory limit: 1.5 GB.** At the limit it is stopped and starts again by itself, so it cannot take the
  computer down, and `systemctl status tidewater-s3` says when that happened. It is enough for about 2,000 buckets. With more,
  set 3 GB on a computer with 4 GB or more; the README says how ("Memory").
- **Plainer words on the pages.** The Overview, Buckets, Regions, All accounts, Settings, Needs you, Connect AWS, the setup
  steps and the uninstall list say things in shorter, everyday words. A bucket is "as set up" or "not as set up", where some
  places still said drifted or differs. The Exposure score on the pages is now the **Safety score** (100 is best), and the
  settings card Recipe is now **Rules for every bucket**. No setting, command or number changed; saved plans still apply.

- **S3 can be turned on from its own page, in seven steps**: what Tidewater does, what it may do, which account, the region, AWS's own
  page, a check of the account, and connected. You can stop half-way and carry on later. S3 gets the same role and makes the same things in AWS
  as before; no new permission. It needs a console that has the page; an older console shows today's setup. A computer that is
  connected already stays connected.
- **While S3 is off for now, everybody sees so on S3's pages**, also people outside the console's team, with a console that knows it.
  Before, they still saw the old page.
- **S3 can tell the Costs tool which buckets no one reads**, with the owner and what each costs a month. It uses what the nightly
  check already keeps, so it needs no new permission and costs nothing. A bucket S3 is not sure of says so and shows no amount. Tag a
  bucket `Keep` to leave it out. Nothing shows yet: it needs a console and a Costs tool that pass the list on.
  The list says which AWS account it is of, by a mark and never by the number, so Costs does not add up two accounts. **Update Costs
  together with S3**: a Costs from before the mark does not take the new list and keeps the last one it had.
- **S3 can hand its buckets to the coming Catalog tool**: each bucket with its owner, description, project, environment, size, number of
  files and encryption. It uses what the nightly check already keeps, so it needs no new permission and costs nothing. While S3 is off for
  now or not connected it hands over nothing. Nothing shows yet: it needs a console and a Catalog tool that take the list.
- **S3 can tell the console which tags your buckets have**, and how many buckets have each value. It uses what the nightly check already
  keeps, so it needs no new permission and costs nothing. Nothing shows yet: it needs a console with one list of tags for every tool.
- **Turn off S3 for now, and connect again with one button.** While it is off, S3 sends nothing to AWS: not from its pages, the
  nightly check or `tw-s3` commands, also after a restart or an update. This computer keeps its key, so **Connect again** needs no
  new stack. Disconnect stays as it is and deletes the key; it works while S3 is off too. It needs a console that shows the two
  buttons. For scripts: a command that would use AWS while S3 is off exits with 1, and `--json` gives the new error `off`.
- **A high-speed bucket's price is the one of its region**, in the plan and in the Overview's costs: about $12 a month for 100 GB in Tokyo,
  where it said $11 everywhere. If you changed `express_cents_per_hundred_gb`, your own number still counts in every region.
- **New bucket leaves "Your own encryption key" out of the list for a high-speed bucket**, where this version cannot use it.
  A console that is not updated yet still lists it, and it is refused as before.
- **Turn off analytics is red**, on its button and on its plan, in a console that knows the mark.
- **The Access card shows everyone who can open the bucket.** It counts who can open, read, write and administer it, and lists each
  person, role and group with one level and the reason. Press a row to see why. **Check again** reads your account again. Public
  access, network and encryption key are in a part of their own below. Until the tool's role has the new read-only rights, the
  card shows the access added here and says that people may be missing. A console that draws "Who has access" (below) shows that
  card instead; `tw-s3 who` has the whole list.
- **`tw-s3 who` shows who can open a bucket, also through their own AWS permissions.** Every user, role and group that can,
  or might, with one level (Read, Write, Read/write, Admin) and why. What can't be told for certain says "Not sure". The
  account's permissions are read once for all buckets, kept in the state folder and read again by the nightly check or
  `tw-s3 who NAME --check-again`. In `--json` it is the new key `identities`; the other keys are as before. The tool's role
  needs new read-only rights for it: apply the new setup file, or run `tw-s3 setup --apply`. Until then the list says that it
  may be missing people.
- **The Connect AWS guide says how to update the stack of an install that is already connected**: how to get the new setup
  file, what to choose on AWS's pages, what changes and what stays, and how to check it worked. You stay connected and keep
  your key.
- **The plan of a new bucket says when a folder's files are deleted.** A folder with days of its own, picked with a layout or typed
  as `landing=30`, now has its own note, first among the notes: "Files in the folder landing/ are deleted 30 days after you add them."
  Before, only the step's line named the days. `tw-s3 new` said it already, so only its `--details` and `--json` show the note too.
- **The plan that adopts a bucket says it too, for files already there**, one note per folder with days, first among the notes:
  "Files in the folder landing/ are deleted 30 days after they were added. Files that are already older are deleted too, and that
  can start right away." Before, only the step's line named the days.
  With object lock on the bucket, the plan also says that locked versions stay until their lock ends.
- **S3 can read the optional monthly budget for the console.** When AWS Budgets has a budget named `tidewater-budget`, the console
  can show its amount, what was spent, its warning points and the addresses it warns (`POST /v1/setup/connect/budget`). Admins
  only, and nothing of it is saved. You make, change and delete the budget yourself in AWS; Tidewater can do neither. **This works
  only for a connection made with an earlier setup file that gave the permission for it, `budgets:ViewBudget`.** The setup file
  no longer gives it. When the budget can't be read, the answer says why in `reason`: `no_answer`, `refused` or `other_kind`
  (changed in AWS to something other than a monthly amount in dollars). If you have
  the permission, you keep it: `tw-s3 setup` leaves it there. It goes when you update the stack in AWS with the new setup file.
  Everything else works as before, and your budget stays.
- **`apt purge` ends by saying what stays**: the system user `tidewater`, with the command that removes it once no Tidewater
  package is left, and anything S3 made in AWS.
- **The console can list the groups in Identity Center through S3**, so an admin picks a group on the console's People page. Admins
  only, read live, never kept; when AWS refuses, it says so. S3's role in AWS needs nothing new.
- **The console can read who is in an Identity Center group through S3**, to give the people in it their roles. Admins only, read
  live, never kept; when AWS refuses, it says so. S3's role in AWS needs nothing new.
- **The Access card is now "Who has access": one row for each person, group or role**, with their level as a list and Remove
  beside it. Pick another level and the plan opens; nothing changes until you confirm. One line says whether the bucket is
  public, and two folded lines say what the list doesn't show. It needs the console that draws it; an older one shows the card as before.
- **Turning analytics on or off for table buckets asks for no typed name.** The plan and the button are enough, on the
  page and in `tw-s3 tables analytics`; a script that still gives `--confirm s3tablescatalog` keeps working. The plan
  says what stops, that your tables and data stay, and that Lake Formation permissions given on the tables have to be
  given again after turning it off. A new event notification asks for no typed name either: it is added beside the others.
  Where something is deleted, cannot be undone or can lock people out, the name is still asked for.
- **Lines about undoing read as such.** "Turn it on again." under a plan looked like an instruction; these lines now say
  "You can turn it on again at any time." or "To undo this: ...".
- **The guide and the README say what the role can read about people.** The role made by the setup file may read the
  people and groups in your Identity Center sign-in list from the start: names, and also email addresses and other
  contact details, which AWS can't leave out. The tool keeps the names, and one-way fingerprints of the rest it needs
  to know who is signed in. `tw-s3 setup` says it too when it gives the role that right.
- **Add access: a link for someone who is not in the list yet.** Under Who, "Add a user or role in AWS" opens AWS's own
  page for users and roles in a new window, where you sign in to AWS yourself. Open Add access again afterwards to see
  the new name in the list. An access point's form has the link too. It needs a console that draws it; an older console
  shows the line under Who as before.
- **Give access: Who is a search** (the bucket's Access card and an access point): search by name and pick one.
  Identity Center's groups come first, then its people (when the Owner list is on), then the account's IAM roles, then
  its single IAM users, each with its kind. A single user's access has to be given again if you later move people to
  IAM Identity Center or Entra, and the plan of a grant to a single user says so. AWS's own service roles and the tool's role are not listed. When
  the tool may not list roles and users, the typed box shows as before, with a full example ARN. A pick is checked
  like a typed value.
- **The forms' Encryption field says what to do when your own key is missing.** On the web pages the refusal reads
  "Your own encryption key isn't set up in REGION yet, and this version cannot set it up from the console. Pick Standard
  encryption for now." instead of asking for a lower sensitivity, which the forms no longer show. The command line's words are unchanged.

- **Cost allocation tags say what agreeing to them does.** In the console, under "Asks you first", this setting shows its
  own line (new field `asks_line` in the settings it sends): billing splits costs by these tags only after someone who
  manages billing turns them on, and Tidewater never does that itself. The other five settings that change AWS keep the
  console's line, which is true of them: each bucket's own repair plan still asks first.

- **The nightly check says how it works.** In the console, the page of the Amazon S3 nightly check now has its steps
  under "How it works", in six short steps: when it runs, which buckets it checks, what it reads, what it compares each
  bucket with, where it saves the results, and how it tells you. A short list says what it never does: change or delete
  anything in AWS, open your own files (it does read the access logs and report summaries that AWS writes, and says
  so), or turn on anything that costs money. The page also shows the last check's figures and the latest checks. For scripts: the manifest's
  agent has a new key `page`, and `GET /v1/pages/check` answers the page (`schemas/pages/check.json`).
- **A plainer line for the last check.** "The 1 bucket as the recipe says." now reads "1 bucket checked, as set up."
  With several: "3 buckets checked, all as set up."; when some differ: "10 buckets checked, 1 not as set up."; with
  none: "No buckets to check yet.". The line a check leaves in Activity follows ("Check: 3 buckets, all as set up").
- **Needs you and Settings say it in the same words.** A bucket that differs shows in Needs you as "Bucket NAME is not as
  it was set up", where it said "no longer matches its recipe". The lines under Recipe and Nightly check in Settings > S3
  are reworded too.
  A script that reads these sentences needs the new words; `--json` output is unchanged.
- **The Overview, the bucket tabs and a bucket's page say it in the same words.** "9 of 10 buckets match the recipe" now reads
  "9 of 10 buckets as set up", "All match the recipe" reads "All as set up", and a bucket that differs shows "Not as set up".
  Its page follows. A script that reads a page's words needs the new ones; `tw-s3 check` and its `--json` output are unchanged.

- **New bucket: a shorter form.** The main window asks the basics (with Encryption), **Storage tiering** and **Tags**.
  Everything else is under **More options**, with **Bucket kind** first: "Standard bucket" (right for almost
  everything) or "High-speed bucket" (S3 Express One Zone: one data center, costs more, no versioning or tiering),
  then Data center, Delete files after, Description and Folders. Picking High-speed bucket moves Storage
  tiering to "Standard only" for you and asks for the data center. Storage class is now called Storage tiering on this
  form, with "Intelligent-Tiering (recommended)" picked at the start. What a bucket is made with has not changed, and
  neither has the command line.
- **New bucket: one Project pull-down.** It replaces "Project or Personal" and the box beside it. "Personal: just for
  you" comes first, with your short name, and is picked at the start; then the projects your buckets already use; then
  "Add a new project…", which takes a new short name (lower-case letters, digits and dashes). The bucket's suggested
  name follows the pick. "Add a new project…" needs a console that draws it; an older console shows "Other…" with a
  text box and works the same. What a bucket is made with has not changed, and neither has the command line; plan
  input with `scope` and `project` is taken as before.
- **New bucket: Data protection is locked at the safe defaults.** It is its own box in the main window, greyed out:
  "Object lock Off · Old versions kept (standard buckets only)", with "Set to the safe defaults. Most buckets never need to change these." To set
  object lock yourself, press **Change protection**, tick "I know what data this bucket will hold and want to set its
  protection myself." and press Unlock; "Back to the safe defaults" locks it again. While the box is locked the bucket
  is planned with no object lock, whatever else the page sends (the form sends `protection_locked`; plan input without
  it, and the command line, work as before). The typed bucket name for compliance mode is unchanged. The chip
  "General buckets versioned" now reads "Versioned (standard buckets)". The box needs a console that draws it; an older
  console shows the three fields openly, as before.
- **Connect AWS: the link back carries a return key.** The template has a new parameter `ReturnKey` (20 to 64 letters,
  digits, `-` and `_`; "Lets Tidewater know the link back came from this stack. Not a password."), filled in by the
  console as a Default in the setup file. `FinishInTidewater` is now
  `<address>/setup/aws?key=<ReturnKey>&from=<value>`; the value to paste (`TidewaterConnection`) does not carry it. The
  route `file` needs `return_key`.

- **Connect AWS is one setup step in the console.** On a packaged install the service now offers the console one setup step, Connect
  AWS, and answers its calls under `/v1/setup/connect/`; the two older setup steps are still answered.
- **The Connect AWS setup file, written for your computer.** The setup can hand out `tidewater-setup.yaml`: the same
  template with your region, Tidewater's address and this computer's certificate already inside, to upload on AWS's
  Create stack page. Nothing has to be hosted by anyone, and nothing is typed in AWS. If you give the stack another
  name than `tidewater` there, Tidewater remembers it and names it again where it says how to undo the connection.
- **Sample mode has a locked file to look at.** The made-up buckets with object lock on (the two ledger buckets) now hold one
  more made-up file, `closed/2026-q3-ledger.csv`, under retention (governance mode) and a legal hold. `tw-s3 files NAME closed
  --object-lock --sample` shows its mode, when its retention ends and the hold, with the two lines that explain them; before,
  no made-up file had a lock to show. The Files card of the sample's pages lists the file too, without its lock: `tw-s3 files` shows that.
- **A part that could not be read says what AWS Support asks for.** When AWS refuses one read and the rest still shows, the AWS
  request ID and time are now kept there too, not only when a whole command or page fails. `tw-s3 check` and `tw-s3 reads` have
  the line "For a support case: AWS request ID …, extended request ID …, … UTC." under each bucket they could not read, and
  `--json` has `details` and `support` in those rows of `errors` and `refused`. On a bucket's page, a line that could not be
  read (Backups, CORS, Replication, Event notifications, Requester Pays, Transfer acceleration, Archive tiers, Inventory,
  Storage Lens, the KMS key, the account's public block, or the whole bucket when the last check is shown) ends its small print
  with the same words. The reason itself reads as before. Nothing is added when AWS gave no answer (no network).
- **The delete plan says when a directory bucket is not empty.** Before, `tw-s3 delete` of a directory bucket (S3 Express One
  Zone) with files in it showed a plan like any other, asked for the name, and only then did S3 refuse. Now the plan's first line
  says it is not empty, with S3's last daily file count and its day, on the command line, in a saved plan and on the bucket's
  page. It is a warning and not a refusal: the count comes from CloudWatch and can be a day or two old, because the tool does not
  look inside a directory bucket. It takes one small CloudWatch request and no new permission.
- **Restore says when the copy is locked.** In a bucket with a default object lock every new version is locked, so the copy that
  `tw-s3 restore NAME KEY VERSION` makes is too, also when the version you brought back was not. The command now says so: the lock's
  mode, when its retention ends, and that the copy cannot be deleted for good until then. Before, it said this only when the older
  version was itself locked or held. It takes one small request; `--json` has the line in `notes`.
- **The check warns when a bucket's policy is filling up.** S3 takes a bucket policy of at most 20 KB. From 16 KB on, `tw-s3 check`
  (and so the nightly check) now has a `Policy size:` line under the bucket with how full it is and what to merge, as the bucket's
  page and `tw-s3 who` already had. It is no difference: the bucket's status and the check's exit code stay the same.
  `tw-s3 check --json` has it as `policy_size`, only when there is something to say.
- **KMS key problems are named on table buckets and directory buckets too.** Before, only an ordinary bucket said when its KMS key
  was turned off, being deleted, gone, in another region or another AWS account's. Now `tw-s3 tables show NAME` and the table
  bucket's page have a KMS key line with what to do, and `tw-s3 check` names it for a directory bucket (S3 Express One Zone) as a
  difference called KMS key. For these two kinds the tool has no repair plan, so the words say what to do instead of pointing at
  the settings. `tw-s3 tables show --json` has it as `key_trouble`, only when there is something to say.
- **See a bucket's CORS rules from the command line.** `tw-s3 cors NAME`, with no choice after the name, lists every rule whole:
  its methods, each website, the headers and how long browsers keep the answer, with what a wildcard lets in and what is too
  wide. It plans and changes nothing. Before, `tw-s3 cors` could only plan a change. `--json` gives the rules as S3 holds them.
- **An access point that is open to anyone lowers the Exposure score.** Before, only the access point list, its card and the check
  said so, and the bucket could still score 100. Now the bucket fails "Own account only", and `tw-s3 exposure` and the Overview say
  "An access point lets anyone in". It counts from the next check on. A point that lets in anyone in its VPC only, or one that Block
  Public Access stops, is not counted. `tw-s3 check --json` has the number as `open_points` in the bucket's `exposure`.
- **See which single files are open to anyone.** `tw-s3 files NAME --acl` shows each listed file's own ACL, and flags a file
  that anyone can read as `OPEN TO ANYONE`, in its row and under the listing, with whether the bucket's Block Public Access
  stops it. It works where ACLs are on for the bucket; where they are off it says that no file's ACL counts. It reads
  one page of one folder at a time, on your own sign-in, which needs `s3:GetObjectAcl`; files it may not read are named.
  Nothing is changed. `--json` adds `acl` to each file and `acl_view` to the page.
- **A plan says when a policy would refuse it.** When the bucket's policy or its KMS key's policy has an explicit Deny for the tool's
  role on something the plan does, the preview says so first, on the command line and in the console, with the action and the
  statement's name. Apply then stops before its first call, so nothing is left half done. A Deny under a condition the tool cannot check
  is said as a "may". Organization policies cannot be seen beforehand; they are named when AWS refuses.
- **The machine can sign in by itself (machine identity).** Setup can make a key and certificate on the machine and
  let it sign in as the tool's role through IAM Roles Anywhere, so no person's sign-in or access key stays on it. The
  plan shows every step (a trust anchor, a profile, one statement in the role's trust), and an undo plan removes exactly
  those. See [docs/machine-identity.md](docs/machine-identity.md). From the command line: `tw-s3 setup
  --machine-identity`, and `--remove-machine-identity` to take it away.
- **Set up AWS in the browser.** With the apt package, the console's first setup connects your AWS account, asks two questions,
  shows the exact changes and their cost, and makes them. Your own sign-in is kept in memory only, and the computer signs in by
  itself afterwards. If it stops halfway, it carries on from what is there.
- **The first check runs by itself.** With the apt package, S3 checks your buckets as soon as the browser setup is done, then every
  night at 02:30. Change the time in Settings > S3 (or `check_time`); it counts at once, with no restart. While a check runs the pages say
  "Checking your buckets…". A check only reads, and turns on nothing AWS charges extra for.
- **`tw-s3 doctor` knows the apt package.** It looks at the service, the package's settings, the console plug-in and this computer's own
  AWS sign-in, and says that your own sign-in is only for commands you type. `sudo -u tidewater tw-s3 doctor` checks as the service.
- **`tw-s3 uninstall` knows the apt package**, and `tw-s3 uninstall --stays-in-aws` lists only what stays in AWS once the tool is gone:
  your buckets, this computer's sign-in and the role, with the exact command to remove each. It removes nothing by itself.
- **Two computers can share one AWS account.** Each has a name of its own. Setup names the others and leaves them alone, and
  taking one away leaves the rest working.
- The apt package now needs the `openssl` package, which apt installs with it.
- **Install with apt** on Ubuntu 26.04 and Debian 13: `sudo apt install tidewater-s3`. It brings the console, and you
  finish the setup in your browser. Nothing is put in your home folder: the programs are in `/opt/tidewater`, the
  settings in `/etc/tidewater` and the notes in `/var/lib/tidewater`.
- **One file's versions, a page at a time.** `tw-s3 versions NAME KEY` lists the versions and delete markers of one file, newest first,
  and gives the command that brings one back. `--at 2026-12-01` finds the version that was the file on that day. Files with thousands
  of versions work too: a page is one request to S3.
- **What one file's old versions cost.** `tw-s3 old-versions NAME --file KEY` counts that file only, with the rule that would trim them.
  The command now counts delete markers too. `--json` adds `file` and `delete_marker_count`.
- **Files by tag.** `tw-s3 files NAME --tag KEY` or `--tag KEY=VALUE` lists only the files with that tag; give it again for more tags.
  It says when files have no tags, names tags that differ only in capitals, spaces or value, and names the files whose tags your
  sign-in may not read, as they may match too. It looks at one page of one folder, with one small request for each file. `--json`
  adds `tags` for each file and `tag_filter` for the page.
- **Why replication fails or lags, on the command line too.** `tw-s3 copy-jobs NAME` now starts with the bucket's replication: what
  keeps S3 from copying, with what to do, as on the bucket page. `--json` has it under `copying`.
- **More causes of failed copies are named**: a KMS key (the bucket's own or the destination's) whose key policy refuses the role
  S3 copies with, and object lock that is on in the bucket and off at the destination.
- **Late copies are marked LATE.** `tw-s3 files NAME --replication` marks a file still waiting 24 hours after it was written, with
  the next step (`replication_late` in `--json`). For rules with S3 replication metrics, the bucket page and `copy-jobs` say how many
  copies wait and how far they are behind.
- **The checksum S3 keeps, for each file.** `tw-s3 files NAME --checksums` shows it (SHA-256, CRC32, CRC64NVME or another), and
  whether it is of the whole file or of the parts it was sent in. `tw-s3 get --json` has it as `s3_checksum`.
- **Downloads are compared with other checksums than SHA-256 too**: SHA-1, SHA-512, MD5 and CRC32, and CRC32C and CRC64NVME up to
  16 MB. Before, a big file with one of these was checked by its length only. `checked` in `get --json` can now be
  `checksum`. When only the length was checked, the command says why.
- **Restores and storage class changes are compared with the original.** When the copy's checksum differs, the command says so,
  ends with exit code 1 and gives the line that puts it right.
- **An empty listing says when files were deleted from there.** Where every file of a bucket or folder is deleted,
  `tw-s3 files` and the console's Files card now say that S3 still keeps old versions or delete markers, with the command that
  shows them (`only_deleted` in `--json`). `files --versions` explains what a delete marker is and how a file comes back.
- **Share links warn sooner about what can stop them, and about KMS files.** `tw-s3 link` now adds a warning that a
  link stops working early if the key that signed it is turned off, deleted or revoked, if the sign-in ends, or if
  access to the file is removed, and that the tool cannot cancel a link once made. A link to a file encrypted with a
  KMS key also says that whoever made it needs `kms:Decrypt` on that key while the key is on, because S3 checks that
  when the link is opened. A link's `works_until` now goes by the longest the kind of sign-in can last even when the
  sign-in reports a later end, and a link to an archived file whose restored copy has already run out is refused with
  the step to restore it again.
- **The nightly check keeps a list of the buckets Tidewater doesn't manage.** For each: its name, its region, the day AWS
  gives for it, and what is in the way of managing it, if anything. `tw-s3 check --json` has it as `unmanaged`. Nothing more
  is read from AWS, and a bucket's own tags are not kept. A page to choose one of them comes later.

### Fixed

- **The place of the last good settings is always shown whole.** With some settings files a part of the folder's name was hidden as if
  it were an account number. The folder now has a name of letters only; a copy under the old name is still used.
- **An undo file's name is always shown whole.** When it ended in 12 digits, that end was hidden as if it were an account number,
  so the name could not be used with `tw-s3 undo`. An account number in the bucket's name is still hidden.
- **A bucket's question under Needs you stays until its repair is made.** Before, looking at the repair plan already took it away until the
  next check. It also stays when the repair failed or stopped part-way, and goes as soon as the repair is made.
- "today" on the Dashboard's requests card goes by S3's own day, which is a UTC day.
- Setup no longer plans to write a role's permissions again when AWS only gives them back in another order. This was
  already so for the main role; now also for the replication, organization and scanner roles.
- `tw-s3 settings --upgrade` run with sudo keeps the owner of your settings file, and gives its copy the same owner.
- `tw-s3 setup` for a second region prints the whole `kms_keys` and `access_log_buckets` lines, the first region
  included. Before, it printed only the new region, and that line in place of the old one lost the first.
- **Tidewater's role can't open the files of a high-speed bucket either**, also when a bucket's own rules would let it: the list of what
  the role may never do now has `s3express:CreateSession`. Nothing Tidewater does needs it. Run `tw-s3 setup` to see the change.
- **`tw-s3 setup --files-role` is gone, with the settings `files_role` and `files_role_name`.** Files open on each person's own AWS sign-in,
  as they already did unless that setting was on. A settings file that has them still loads and says so. If you made the role
  `tidewater-s3-files`, it stays in AWS and nothing uses it: delete it in IAM, under Roles.
- **The role Tidewater works through no longer trusts the whole AWS account** once a computer signs in with its own key: only that
  computer may use it. This changes the setup file and `tw-s3 setup`. On that computer `sudo tw-s3` goes on working: for S3's settings it
  now uses the computer's own sign-in, and for files still yours. To run `tw-s3` for S3's settings from another computer, name your role
  in the setting `role_trusted` first, and run `tw-s3 setup`. Your stack in AWS stays as it is until you update it.
- **`tw-s3 setup` stops when it finds nobody who may use the role**: no computer with its own sign-in, and no name in the setting
  `role_trusted`. Before, it let the whole AWS account use the role.
- **Remove access works also when the bucket's encryption key settings were changed by hand.** It was refused until they were repaired. The plan
  says "The bucket's key stays as it is."
- **Changing a file's storage class, and bringing back a version, say what the copy leaves behind** when the file has, or may have, its own key
  or access list: "The new copy uses the bucket's encryption and access, not the file's own."
- **Other users of the computer can no longer read S3's settings**, which name the AWS account, the role and buckets: neither the
  package's settings file nor what the pages saved. A mode someone chose stays. `tw-s3` on such a computer now needs sudo, and says so.
  With sudo it uses your own AWS sign-in, also one made with `aws sso login`. Root doesn't open your AWS files.
- **The S3 Dashboard opens again when the daily storage report isn't offered** and a bucket has the tip about earlier versions. It
  showed an error.
- **Who can reach a bucket reads square brackets in a policy's action as AWS does**, as plain letters. `s3:Get[Oo]bject` gives no
  one access to files, and is no longer listed as Read.
- **The plan for the daily storage report sees every paid extra** that somebody turned on in AWS for that report. It missed those set
  for the buckets only, and could say there was nothing to do.
- **A page over all buckets waits once for the page before it**, at most a minute. In a large account it could wait a minute for each
  of its parts.
- **"No one outside your AWS account can open this bucket" is no longer said** when a role on the list may be used by another account's
  user or role whose own name has your account number in it.
- **Who can open a bucket: a group from Identity Center stays on the list** when a role of another account with the same name as the group's
  sign-in role has access too.
- **`tw-s3 uninstall` prints commands that work for a folder with a space in its name.** `rm` on such a folder in your home folder
  deleted nothing, or could reach another folder.
- **`tw-s3 setup` can correct who may use the backup or replication role again.** It stopped each time and said, wrongly, that this
  had changed in AWS while setup ran. Now it looks at the right role, also for the organization's read role.
- **The nightly check keeps everything it has to say about a bucket that also has an access point made by hand.** Its words on
  MFA delete, on an old permission on the encryption key and on settings left as found were replaced by the number of settings.
- **The form for a bucket you already have says "It is open to the public." in more cases where it is**: also when the policy
  names everybody in a list, or has a condition that keeps nobody out.
- **`tw-s3 restore` no longer replaces the file for good without asking** where versioning is paused, the file as it is now has no
  version ID and your sign-in may not list the versions. It now stops and asks for `--for-good`, as it does when it can list them.
- **Giving a group access takes everybody in it.** People whose name has no Latin letters, or is only a number, were left out
  without a word.
- **A high-speed bucket you only look at is no longer said to take requests without TLS** when its access rules refuse them.
- **Downloads work on drives without hard links**, such as many USB sticks and shared folders. `tw-s3 get` stopped there with "Operation
  not permitted" after the whole file had come, and kept nothing. A file already there is still never replaced without `--overwrite`.
- **Security: AWS's own words no longer show a key or a token.** When AWS refused this computer while you connected S3, the page showed
  AWS's answer whole. If AWS had quoted the request in it, a key ID or a token was there too. They are now masked, on that page, in the
  log and in the errors of `tw-s3`, also a private key and a password with a longer name (`DB_PASSWORD`).
- **`tw-s3 setup --log-buckets` no longer loses a rule somebody adds to the log bucket while setup runs.** It looks once more
  before it writes the bucket's policy, and stops if the policy changed. Run setup again and it goes on.
- **An AWS sign-in that ran out is said in one sentence everywhere.** There were two, for the same trouble. The one for no network, where a
  plan's result or a kept check gives the reason, now says to check the region's name too.
- **`tw-s3 install` without `--apply` says what it would do about a token file others can read.** It said the file can't be
  used, though `--apply` makes it readable by its owner only.
- **`tw-s3` starts faster**: a command loads the pages and the console's part only when it uses them.
- **Seven messages now say what to do next**, for example "Nothing was started yet. Go back and choose buckets first."
- **The pages say in plain words why a change was not made**, and what to do next: when something else changed the bucket's tags, the
  bucket isn't managed, the name is taken, or the connection to AWS was lost. A bucket deleted from its page is said to be deleted, or
  still shown by AWS. Managing several buckets gives the same reasons. `tw-s3` keeps its own sentences.
- **Taking over a bucket again says what it removes**, as the first time does: access rules, clean-up rules, public access, files and old
  copies that are deleted, and new encryption. This is for a bucket whose tags were changed by hand. "Only its tags" is refused when the
  ManagedBy tag is almost Tidewater's; before, it changed every setting.
- **Plans and undo notes from before the new ManagedBy tag work again** for backups, access points, scans and table buckets.
- **A busy bucket no longer keeps the access logs of the others unread.** Each night begins with the bucket that has waited longest.
- **A storage report that unpacks to more than 200 MB is not read**, so it can't use up the computer's memory.
- `tw-s3 reads` ends its first line with one full stop and no longer tells you to run `tw-s3 reads`.
- **A change says "done" only when Tidewater's look afterwards bears it out.** A tag that a change should have removed and that is still
  there is now named, also after "stop managing". New and removed tags that S3 shows a few seconds late are waited for. A high-speed
  bucket is called deleted once S3 no longer lists it.
- **After a lost connection a change no longer says "Nothing was changed" when an earlier try may have arrived.** It says that the step
  may or may not have been made, and the undo note says how to go back. This is also said when AWS could not be reached at all, as the
  two can't be told apart.
- **An old undo note no longer lets `tw-s3 delete` remove a later bucket of the same name.** The note counts only while the bucket has no
  tags and was made when the note says.
- **A plan file changed by hand is refused** when the bucket is not managed by Tidewater, or when the file does not say how the bucket was.
- **A tag somebody adds while a change is being made is kept.** The change stops before it writes the tags.
- **`tw-s3 apply --resume` goes on only with a bucket that plan made.** Before, it also took over any bucket of that name in the
  account, replaced its access rules, clean-up rules and tags, and S3 then deleted files older than the plan's days. Now an undo
  note must say that this plan made the bucket; otherwise nothing is changed.
- **Security: the names of your Identity Center groups and sign-in roles are for admins only.** Before, anybody who could reach S3's port
  could read them, without a sign-in. To pick a group's role in Settings you need a console that takes the fields from S3's settings; an
  older one shows the rest of the page and says so.
- **Security: nobody can finish, stop or add to an upload that somebody else started,** and a finished upload writes over a file only when
  the person said so. After a restart of S3 it asks again.
- **Security: an address with an encoded letter is refused.** Such an address went past three checks, for admins only.
- **`tw-s3 rm --folder` stops when AWS does not let you list the folder you typed.** Before, `/reports/` could become `reports/`.
- **A bucket whose access logs could not be read is no longer counted as forgotten.** Its line says "Not sure" and why.
- **A power cut can no longer leave an empty settings, plan or undo file.**
- **Steps on AWS's pages call a button a button.** The steps for a new setup file name the Update, Next and Submit buttons.
- **`--open` no longer obeys a web page open on the same computer.** It answers only at its own address and takes nothing from another
  site. A script of yours that sends something to it needs the header `Content-Type: application/json`.
- **Clearer words for taking S3 out of the stack your tools share.** The setup, `tw-s3 uninstall`, apt and the guide now say where the
  setup file without S3 comes from: disconnect S3 in the console first. They also say that you can delete the stack when no other tool
  uses it. Three other messages are shorter or plainer: the monthly budget, somebody else's AWS sign-in, and an upload started with
  another one.
- **S3's AWS role can do less.** It can now change or delete only the backup plans S3 made, which it knows by their `ManagedBy` tag, and
  it reaches the Glue catalog of its own AWS account only. Before, AWS let it change any backup plan in the account. A connection made
  with an earlier setup file goes on working; updating its stack in AWS makes its role smaller too. Two things to know after that: if
  somebody took the tag off a plan S3 made, put it back before you change those backups or turn them off here. And if you gave
  `managed_by` a value of your own, run `tw-s3 setup` again after the update, or S3 can't set backups.
- **Exporting all buckets no longer stops at a bucket where Tidewater manages only the tags.** `tw-s3 export --all` leaves such
  buckets out, exports the rest, and names the ones it left out in the terminal and at the top of each file. When there are no
  others, it says so and makes no folder. Exporting one bucket works as before.
- **S3's own page in the console says more exactly what Tidewater may do.** It can also see the names of files (never what is in them),
  the rules of your encryption keys, and AWS would let it change backup plans in AWS Backup. The price line adds AWS's normal price for
  the files you store. What the role may do has not changed.
- **S3 no longer says that the AWS console can turn MFA delete off.** It can't: only the root user can, with a command. The bucket's page,
  `tw-s3` and the errors page now say so.
- **Clean up says in plain words which checks are off** and what each would find, and "Waiting for the first daily check" before
  there is anything to show. Its filter for buckets no one opened is now called **Unused buckets**. "No one" stands in the place of
  "nobody" on every page, in the messages and in the terminal.
- **Clearing unfinished uploads asks for the bucket's name first**, as old versions and emptying a bucket do: on Clean up, on the
  Storage card and in `tw-s3 change` and `tw-s3 storage` (add `--confirm NAME` to a script that sets fewer days). Keeping them longer,
  a repair and choosing a bucket for Tidewater ask nothing for it.
- **Clean up says plainly what it can't check.** Without a log bucket one line says that old versions, unfinished uploads and unused
  buckets can't be looked for yet. While S3's first daily report is on its way, it says when to expect it.
- **Many sentences are shorter and plainer.** They are on the Overview, under Needs you, on Clean up and Why it grew, in the
  plan of a new bucket and in the plans that block marked files. The button that ends the blocking says "Stop blocking marked files"
  everywhere. When AWS refuses to show the budget, S3 says why, and where to see it in AWS. The plan of a new bucket no longer says
  twice after how many days a folder's files are deleted. A change that a restart stopped, and what `tw-s3 setup` says about a role
  the setup file made, are plainer too.
- **Somebody who can delete files but not add them is shown as "can't add"**, on the Access card and in `tw-s3 who`.
  Before, only the level was shown, and the card's opened row said they could add files.
- **Security: `sudo tw-s3` keeps out of the service's folder also when the package's settings file is named.** With `--settings` or
  `TW_S3_SETTINGS` naming `/etc/tidewater/s3/settings.toml`, root (or another person) still used the service's folder. Now each
  person's notes go to their own private folder, as they do without it. The service itself keeps its folder.
- **A wrong data center for a high-speed bucket is answered with one that works.** For us-east-1 the message suggested use1-az1,
  where AWS has no high-speed buckets. It now names a zone ID from AWS's own list for the bucket's region, on the form and in the
  terminal, and says so when a name like us-east-1a was given in place of the ID.
- **No repair plan is offered where it would have no steps.** On the Overview and the Buckets tab, a bucket whose only trouble is
  that its copies to another bucket stopped still had a repair plan, and that plan was empty. The Overview now has "See what is
  wrong" there, which opens the bucket's page with the cause and what to do, and the Buckets tab says "Its replication needs a
  look". The same goes for other trouble no repair plan fixes, such as missing inventory reports or an access point made by hand.
- **Several people at once no longer fill the memory in a large account.** With 5,000 buckets, ten people on the Overview
  together took over 4 GB; now it is under 1 GB. The large pages are made one after the other, and no one waits longer for it.
- **Security: All accounts keeps to the settings' own AWS account too.** Signed in to another account than the one the settings name
  (`account_id` or `role_arn`), the other pages refused, but All accounts, and pages and changes in an account listed there,
  still went ahead. They are now refused the same way, and that sign-in's organization is not read or kept.
- **Security: `tw-s3 accounts --refresh` keeps to that account too.** Signed in to another account, it read that sign-in's
  organization and kept the list for the pages. It is now refused, and a list kept before this update is read again once. To run
  it from the organization's management account, set `org_role_arn` to the role there.
- **A bucket whose only trouble is its encryption key is no longer offered a repair that cannot help.** Needs you, the
  Overview and the Buckets list say its key needs a look and what to do, without a Repair button.
- **Undoing access on an access point names the right command.** The way back was given as adding the access point again; it is
  now the `tw-s3 revoke` or `tw-s3 grant` line for that access.
- **Sample mode.** File links use the bucket's own region, as on AWS. Stopping the sample with a stop signal removes its temporary
  folder.

- **Name patterns for EC2 servers in the shared naming file no longer stop S3.** Before, S3 made no plan for a new bucket when the file
  had the table `[ec2_server]`. Add that table only when every Tidewater tool on the computer has this update; an older one still
  refuses the file.
- **The package asks for a console that is new enough for S3**: the console says so itself (`tidewater-console-tools`, 5 or newer),
  next to its number (0.3.0-18 or newer). When no such console is on offer,
  apt refuses and changes nothing; the README says what to do then.
- **The log of a nightly check run by cron no longer grows for good.** `check.log` in the state folder keeps the last 14
  nights, and at most 5 MB of earlier ones. A cron line you installed before has the limit after the update; you change nothing.
  The first check after the update takes the older nights out of the file.
- **"Not connected" is said of S3 only.** Before S3 was connected, its pages, refusals and `tw-s3 doctor` said "AWS is not set up yet"
  or "This computer is not connected to AWS", also where another Tidewater tool on the same computer was connected. They now say that S3
  is not connected. Added after another tool, S3's Connect AWS starts in the region that tool uses, with a console that hands it over.
- **A restart or an update no longer cuts a running change in half.** Told to stop, the service takes no new change, lets the
  one that runs finish (up to 75 seconds) and then ends; pages go on answering meanwhile. A button pressed in that moment says that
  S3 is restarting and that nothing was changed. If a change takes longer, Needs you says after the start what was made and what not. The
  update that brings this still stops the older version the old way.
- **A role or stack deleted in AWS shows within about ten minutes**, not at the next page that needs AWS. The service asks AWS who it is
  every ten minutes (free, and it needs no permission). The Overview, Buckets and Regions then say "Not connected to AWS" and from when
  what they show is.
- **One number of what needs you, the same in S3's header on every tab and on its Home card.** It is what waits
  for you: the items in Needs you. All accounts now shows it too. Before, the numbers differed from place to place.
- **How to access and a bucket's page say where to find who else can open it**: the bucket's Access card. They said that such a
  list needs a paid AWS check.
- **An empty access list says "No one is on this list right now."** It said that no one had been given access yet, also after the last
  person was removed.
- **Someone who may only look no longer reads about buttons they don't have**, on the tips, the clean-up plan, an empty list of
  access points, a bucket's size limit and its malware scanning. The savings tips health check no longer shows a command.
- **Disconnect from AWS also deletes what was kept about other accounts.** The copy of who may do what in an account under
  All accounts stayed in the state folder; now every copy goes.
- **Your own account's permissions are kept once.** Opened from All accounts, its Access card read and kept them a second
  time, and the nightly check never read that copy anew. The kept file is also about half the size.
- **The error list, `docs/errors.md`, has three lines it lacked**: request numbers that are on already, machine identity on
  Windows, and a role setup can't tell is the setup file's. Each says what it means and what to do.
- **The plan for removing access no longer says "They can see the names of the files".** It read as if they kept that. It now
  says what they lose, and that access given some other way is not changed.
- **Request numbers: pick the bucket from a list you can search.** "Turn on for a bucket" on the Overview opened a card
  with a numbered row and a button for each of the first twelve buckets. It now asks for the bucket in one field that
  holds every bucket, says the price, and has one button, Turn on, which opens the plan as before. A bucket where they are
  on already says so in the list, in grey. When only one is left to turn on, it is picked for you.
- **An access plan names the bucket it is for, and so does the card when it is done.** Giving and removing access, on a
  bucket or through an access point, said what changes but not where.
- **A public bucket's Details name the button that closes it, See the repair plan**, where they gave a terminal command.
  `tw-s3 who` still names the command.
- **"Express" is said once** on a high-speed bucket's page and in the check's line, and the word's explanation no longer
  repeats the full name.
- **The pages' refusals are sentences, and none sends you to a step the console does not have.** A refusal began with a
  name from the code ("backup_role_arn: ...", "kms: ...", "who: ..."); now it is the sentence alone, or starts with the
  field's label on the form ("Environment: pick one of ..."). On a bucket that needs a key of your own in a region with
  none, every form now says that this version cannot set one up from the console, where each pointed to another form that
  was refused too. A bucket that gives access to an AWS account outside the install's list names what works: remove that
  access on the bucket's Access page. For scripts: `message` in the service's 422 answers no longer starts with the field's
  name; the names are the keys of `problems`, as before. The command line's format is unchanged; `tw-s3 grant` on a
  bucket whose region has no key now names `tw-s3 setup --kms` in place of a repair that was refused too.
- **Before AWS is connected, Tables and New bucket say so.** Tables shows an empty list with "AWS is not set up yet" and
  what to do, and New bucket says the same after Continue. Both said "something went wrong on its side; try again in a
  minute", though nothing was wrong and waiting did not help.
- **A computer connected with the setup file is no longer offered what it cannot do.** On such an install the pages no
  longer show Set malware scanning, or Replicate in the form for a role's access on a bucket with its own key. Each of
  these ended in a refusal from AWS. Set replication, Set backups, Set inventory reports, the Old versions and uploads
  figures, Forgotten and the Access logs count are shown there once the setting their setup step gives is in the
  settings; before, they ended in "run tw-s3 setup". An install made with `tw-s3 setup` shows everything, as before.
  `tw-s3 scan` on such an install now says at once that the bucket is outside `scan_buckets`, where AWS refused it; the
  other commands are unchanged.
- **An old permission on a bucket's encryption key, left for someone who has no access any more, is now found and can be
  removed.** The nightly check reports it as "Old key permission" with who has it. Remove on the Access card, on Needs you, or
  `tw-s3 revoke`, takes it away and changes nothing else. A key permission this tool did not make is never touched.
- **A change of level that stopped part-way no longer leaves an old permission on the bucket's encryption key.** On a bucket
  with its own key, giving a role or single user their level again, or removing it, now also takes away what the stopped change
  left there. The plan says so. The old permission opened no file.
- **`tw-s3 who` tells an older grant from today's.** Both said "read-write", so the list could not answer who can delete. One made
  before today's levels now says "can read-write, can't delete" or "can read, can't list", also on How to access; `--json`
  has the shown level as `level`, and `access` is unchanged.
- **The README says who can open old versions.** Among the levels only Admin can, by the bucket's policy. With the setting
  `files_role` on (off by default), Read and Read/write can too, through that role. It also said "never old versions" of an
  Admin, who can open them and can change the clean-up rules that remove them. No right changed.
- **Admin for a role or a single user on a bucket with its own encryption key can be given.** It stopped with an error
  instead of a plan. The role or user gets the same two uses of the key as Read/write (open and add files), never the
  key itself.
- **Request numbers are no longer offered for an S3 Express One Zone bucket.** Requests and errors showed a button and a
  price for it, and then always refused. The page now names such a bucket under "Not offered for", and the counts ("on for
  1 of 9") and the month's price leave it out.
- **Set network-only access gives the true reason when a bucket gives access to an account that is not in
  `grant_accounts`.** It showed a plan and, after the confirmation, said the bucket had changed when it had not. It is now
  refused on the form, which says to remove that access first, on the bucket's Access page.
- **Connected with the setup file: request numbers can be turned on and off, and the Owner list from Identity Center
  can be read.** The role the setup file makes lacked the right to switch a bucket's paid request numbers, so "Turn on
  for a bucket" on Requests and errors ended in a refusal after the price was confirmed; and it lacked the four reads of
  the Owner list, so the list stayed empty after the switch in Settings > S3 was turned on. The setup file's role now
  holds both. The tool still turns request numbers on only for a bucket it manages, and only after the price is shown
  and confirmed; of Identity Center it reads names of people and groups and who is in a group, and changes nothing.
  An install that is already connected keeps its old role until its stack is updated with the new setup file. The role
  `tw-s3 setup` makes is unchanged.
- **`tw-s3 setup` never takes away what the setup file gave the role.** On an install connected with the setup file,
  `tw-s3 setup` keeps the role's right to switch request numbers on any bucket and its reads of the Owner list, and
  says so in its plan under "Already there". When the role holds only part of them, or holds them under other names,
  setup cannot tell whose role it is: it stops, leaves the role's permissions as they are and says how to go on. A role made by `tw-s3 setup` is
  written exactly as before.
- **`tw-s3 setup --apply` makes no change at all when something is in the way.** Before, it made the other parts of the
  plan and could end in "Result: done." or "everything is there", and Settings > S3 could say that the role has what
  this version needs. Now it stops first and says why, as the console's setup does; the preview says that it would.
- **Request numbers are switched only on a bucket the tool still manages.** Applying a plan now reads the bucket's tags
  again and stops when the ManagedBy tag is gone or another tool's, and when the plan file holds anything but the
  tool's own setting. The right in the setup file's role now covers buckets of the stack's own account only.
- **The tool's role changes bucket settings only in its own account.** Before, the role itself had no such limit, so if
  another AWS account let it in, AWS would have allowed it to change that account's buckets. The tool never did: each of its
  calls names the account the bucket must belong to. Now the role has the limit too. Making a bucket has none and needs none:
  a new bucket is always your own account's. Access points, Express buckets and table buckets have the limit too. An install that is already connected goes on working with its old role; it
  gets the limit when its stack is updated with the new setup file, when you connect again, or with `tw-s3 setup --apply`.
- **`tw-s3 setup` works with many managed buckets.** The role it makes names each managed bucket, and from about 73 buckets on
  (sooner with long names or more encryption keys) it was longer than AWS allows, so the role could not be made or updated. Setup now names as many as fit and says which it left out. For
  those, turn request metrics on or off in the S3 console; everything else works on them as before. A role made by the
  setup file is not affected.
- **An account with no Identity Center says so.** With the Owner list switched on, Settings > S3 and `tw-s3 owners
  --refresh` now say "No Identity Center was found for this AWS account, so there are no people or groups to list."
  and name the region that was looked in, where they said Identity Center did not answer.
- **S3 has its own Disconnect.** Settings, AWS connection lists each tool with its own Disconnect, and S3's settings page shows
  its account, region and stack with the same button. Disconnecting S3 leaves your other tools connected. It needs the
  console that has "AWS connection" in Settings.
- **"Connect it again" works while S3 is still connected.** When the stack was deleted in AWS and made anew, connecting again
  was refused until you had disconnected first. Now the new stack in the same account takes the old one's place. A stack
  in another account is still refused: disconnect S3 first.
- **After a disconnect the status says "AWS is not set up yet"** and leads to the step that connects it, where it went on
  showing the last check.
- **Disconnect from AWS ends Tidewater's access at once.** Before, the running service could go on using AWS for up to an
  hour after this computer was disconnected. Now every plan and change after it is refused, and a change being made stops
  at its next step and says so. Connecting again works as before. The console's page gets what it needs from this tool:
  whether this computer is connected, where the stack is, and what stays on your buckets.
- **Off stays off after a restart, and on an install that was never connected.** On a cloud machine with an AWS role of its
  own, the installed service could sign in as that role once it was started again after Disconnect from AWS, or before
  AWS was ever connected. Now it goes to AWS only with a sign-in saved for it, and otherwise says "This computer is not
  connected to AWS". Commands run as the service's user follow the same rule; your own command line, sample mode and the
  container image do not change. **If you rely on the machine's role today without having set it anywhere**, name a role
  in the settings (`role_arn`), or say so in the service's AWS config (`credential_source = Ec2InstanceMetadata`).
- **The Connect AWS guide says what stays on your buckets after a disconnect** (access you gave, request numbers,
  notifications, archive tiers, access points, copies, locks), so you can turn off what you don't want first.
- **Disconnect from AWS no longer lists malware scanning where it cannot be on.** On a computer connected with the setup
  file, what stays on your buckets named scanning and its cost, though nothing there can turn it on. The list and `tw-s3
  uninstall` now leave it out, unless `scan_buckets` names buckets. An install made with `tw-s3 setup` still names it.
- **`apt remove` and `apt purge` say truthfully what is still in AWS.** After Disconnect from AWS they said "AWS was never
  set up here"; now they name the stack, the key and the buckets that were there. While connected, the list names the stack
  to delete (`tidewater`) in place of its parts one by one, and the sign-in's profile by its real name. `tw-s3 uninstall`
  does the same. Disconnect keeps the names (never the account number) in the state folder; `apt purge` deletes them. For
  scripts: `tw-s3 uninstall --json` has a new text `about`, there only when there is something to say first.
- **`apt remove`, `apt purge` and `tw-s3 uninstall` also say what stays on this computer**: the system user `tidewater` and how to
  remove it, lines in the system log, and, until a purge, the settings and notes with your AWS account number in them. They and the
  guide also name the `cf-templates-` bucket AWS made for the setup file. Nothing more is deleted than before. For scripts:
  `tw-s3 uninstall --json` has a new list `stays_here`, with the apt package only.
- **The README and the Connect AWS guide agree on connecting again**: delete the old stack first, since a second one in the
  same account stops. Both now give the names the computer's sign-in really has in AWS.
- **High-speed buckets: your own encryption key is no longer offered where it could not work.** Tidewater's role may not
  use the key as S3 asks for such a bucket, so New bucket goes back to Standard encryption when you pick High-speed bucket and
  says why. It used to ask for a key ARN in the settings. A key you set by its ARN yourself works as before.
- **Deleting a high-speed bucket that holds files says so.** The bucket's page says up front that only an empty bucket can be
  deleted and that this version cannot empty a high-speed one; when S3 refuses, the page gives that reason instead of "The
  change did not go through". For scripts: the apply's status is then `refused`, not `failed`.
- **An access point of a bucket with its own encryption key no longer shows Give access**, which was always refused there. The
  point's page says to use Add access on the bucket's page, which also lets people use the key.
- **An event notification that overlaps another** no longer tells you to remove the other one, which no page can do.
- **Uploads to a bucket with your own encryption key keep working after the stack is deleted.** Such a bucket (marked
  confidential or restricted) named the key by its alias, `alias/tidewater-buckets`. Deleting the stack deletes the alias
  and keeps the key, so new uploads would have failed. Buckets, and the copies replication makes, now name the key by its
  own ARN. Your settings stay as they are and the tool's role needs nothing new. For a bucket made by an earlier version
  the check now says "1 setting differs from the recipe" and why; the repair plan puts it right once you apply it, and
  nothing changes by itself. Access already given stays. A replication rule made by an earlier version keeps the alias
  until you set replication again; the nightly check, the bucket's page and `tw-s3 copy-jobs` (`key_by_alias` in `--json`)
  now say so, with the command to use.
- **A bucket's Access card says first who has access, and whether it is shared outside your AWS account.** Each grant
  is a row "Has access" with a short name, such as "AdministratorAccess (sign-in role): Read, whole bucket" (an IAM
  Identity Center role by its permission set's name), and AWS's full name in small print under it. "Public access" says
  "Off. This bucket's own settings don't share it with anyone outside your AWS account." only when the bucket's policy and the access
  given here were read and name no one outside; otherwise it says who outside, or what could not be read. "Not checked"
  says what the card cannot see and where to look it up, and "Free extra check" shows when this account has none of AWS's free checks for
  access from other accounts set up in the bucket's region. A network rule reads "Only through your private network (VPC endpoint ...)". The policy's
  size shows only when it is filling up. Remove names who loses access, such as "Remove AdministratorAccess (Read)", on
  the plan's button too; what it removes is unchanged. The card's chip reads "Closed to the public" where it read
  "Public access blocked".
- **New bucket no longer says old versions are removed "after the retention".** That was not true: an old version is
  deleted a fixed number of days after it was replaced or deleted, whatever Delete files after says. The line under
  Versioning now reads "Old versions are kept 7 days, then deleted." with your setting's number, and a bucket's page says
  the same under Versioning. What the tool does is unchanged.
- **The help under "Lock each object version for (days)" is true, and the same on New bucket and Turn on object lock.** It
  said the box may stay empty; where files are never deleted the form asks for the days. It now reads "Leave empty to
  lock files for as long as they are kept. If files are never deleted, enter a number of days." On New bucket the empty
  box also says "With Object lock on, enter days" while Delete files after is Never, so you see it before Continue. What
  the forms accept is unchanged. The help of `--lock-days` (`tw-s3 lock` and `tw-s3 new`) and the README say the same.
  On Storage, "0 goes back to 7 days" replaces "0 is the default (7 days)" under Keep old versions for. Add
  access point's Only from VPC says the same sentence as a pull-down and as a typed box.
- **Help under a form's fields fits on one line.** On a wide screen many lines were cut with "more" beside them. On Add
  access, Who now reads "Groups and people are from AWS's sign-in list." (or "Search by name: a role or user in your
  account." without the Owner list), Folder reads "Leave empty for the whole bucket.", and while Admin is picked "Admin
  always covers the whole bucket." The paragraph at the top says in plain words what the form does and that the bucket
  stays private; the policies it writes are in the plan, as before. The other forms were shortened the same way: New
  bucket, Change settings, Event notifications, Add access point, the table bucket forms, Replication, Storage, Turn on
  object lock and Size limit. Where a line lost a detail, the form's top paragraph, the grey example in the box or the
  plan says it. Four lines keep their length, with "more": Storage transitions, Custom steps, the storage classes of a
  replication's copies, and Only from VPC as a typed box ("Leave empty unless only one private AWS network should
  reach it.").
  Versioning now reads "Old versions are deleted 7 days after they are replaced, or when a longer lock ends." with your
  setting's number, and a bucket's page says the same under Versioning. What the tool does is unchanged.
- **Help under a form's fields is no longer cut with "more" on a wide screen**, with a console that shows two lines of
  help. Most lines read as before. Shorter now: on Add access and Give access, Who reads "Groups and people are from
  AWS's sign-in list." (or "Search by name: a role or user in your account." without the Owner list), and the paragraph
  at the top of Add access says in plain words what the form does and that the bucket stays private; the policies it
  writes are in the plan, as before. Change settings' Owner, Event notifications' Send to and Add namespaces are shorter
  too; what they lost is in the plan or the form's top paragraph. Only from VPC says the same sentence as a pull-down and
  as a typed box. Two lines keep their length, with "more": Custom steps and the storage classes of a replication's copies.

- **Admin for a role or a single user on a bucket with its own encryption key can be given.** It stopped with an error
  instead of a plan. The role or user gets the same two uses of the key as Read/write (open and add files), never the
  key itself.
- **When Tidewater's way into AWS is gone, the pages say so.** With the stack or the role deleted in AWS, a page said "The AWS
  sign-in has run out ... aws sso login", which is no help on a computer that signs in by itself, and Home went on saying
  Healthy and "Nothing needs you" until the next nightly check. Now the answer says that the connection is gone and to
  connect again, and from that moment the status is broken and Needs you has an item, until a call to AWS works again.
  Its Check again asks AWS once. No network, a wrong clock and a busy AWS are said as what they are.
- **Empty and the size limit work on a bucket whose region has no encryption key of your own set up.** Neither needs the key,
  but both were refused there, on the pages and in the command line. The bucket's encryption stays as it is.
- **While S3 empties a bucket, and when a bucket to delete is not empty, the page names its own button.** Change settings, Change
  storage, Use Intelligent-Tiering and Delete named a terminal command. The command line still names the command.
- **On Windows, the kept copy of the last good settings can be used.** For a settings file made there, the copy had broken line
  ends. Times also show a short zone name, such as ET, in place of Windows' long one. Windows is still not supported.
- **`tw-s3` starts on Windows, and the README and guides say that Windows is not supported yet.** They said it runs there;
  it has not passed a test run there. It stopped with a Python error before any command ran, and then in every command that
  reads the settings; both are mended. Machine identity (this computer's own AWS sign-in, `tw-s3 setup --machine-identity`)
  is not available on Windows and now says so in one line. Nothing changes on Linux and macOS.
- **Plans in the console show plain words only**, for New bucket, Add access point, Give access,
  Change settings, Delete and Empty: what will happen, with the costs, the deletes and what cannot be undone always in
  view. The exact AWS calls and their parameters are sent apart as the technical details, for the console to fold. A
  new access point's plan no longer shows the `tw-s3 grant` command in view; it says where to give access ("open
  Access points on the bucket's page, pick the point, then choose Give access") and the command is in the
  technical details. `--json`, saved plan files, the commands and what a plan does are unchanged.
- **Add access point: pick the VPC from a list**: Only from VPC lists the bucket region's private
  networks by name and id, with Any network first and Other… for an id. The role gets one read-only right for it,
  ec2:DescribeVpcs; a connection made with an older setup file keeps the typed box, with an example id in it
  (to get the list, update the connection with the new setup file). The form says first what an access point is, and
  the help lines are one short sentence each. A plan for a point that only one network reaches says that its network
  can't be changed later (a new access point is the way).
- **Help under a field is one short sentence**, so a computer screen shows it whole: Owner says "Who is
  responsible for this data.", Project "Starts the bucket's suggested name.", Environment "Goes in the bucket's suggested name."
  (suggested: a name you type yourself is kept as typed), and Only from VPC "Leave empty unless only one private AWS
  network should reach it."
- **The role can see the names of the account's roles and users**: the Tidewater role always has two
  read-only rights, iam:ListRoles and iam:ListUsers, for the Who search on Give access; it can't change a role or a
  user. AWS's lists hold some basic details of each; Tidewater uses only the names and ids, and keeps them in memory only. iam:ListRoles is no longer added only with group grants on. A connection made with an older setup file keeps
  the typed box until the role is set again (`tw-s3 setup`, or the newer setup file).
- **Give access** (the bucket's Access card and an access point): the forms are titled Give access,
  and each level says what it really allows (adding a file can replace one of the same name; a role's Read and add never
  deletes). A read-only access point offers only Read, saying why, and the plan refuses more with the same words. Who
  says what to type; without Identity Center a bare name is refused on both forms (only an ARN of this account).
- **How to access: the HTTPS address names the file in plain words**: it ends in `your-file-name`,
  not `<key>`, stays text to copy (never a link), and says under it: "Only apps and people with permission can open this.
  In a browser a private bucket answers Access Denied, and that is right." The command line keeps `<key>`. No
  page links to an address with a placeholder or to an S3 file address.
- **Every form's button now says Continue.** It said "Show the plan". It does the same thing: the next page shows what
  would change, and nothing changes until you confirm. Replication and Backups keep "Show the plan and its cost".
- **The last button of every plan says what it does.** It said "Make these changes". A plan that makes something names
  it (Create bucket, Create access point, Create table bucket, Create namespace), a plan that changes settings says
  Save changes, and giving access says Give access. Request metrics and Storage Lens keep "Turn on for ... a month" and
  "Turn on (free)".
- **A button that takes something away says so, never "Save changes".** Remove access, Empty bucket (Stop emptying to
  stop), Adopt bucket, Repair; Delete bucket, Delete access point and Delete table bucket (the name is in the plan and in
  the box to type, so a long name no longer makes a button wider than a phone's screen); Turn off backups, Turn off
  malware scanning, Turn off network-only access, Turn off replication, Turn off analytics. A change that has S3 remove
  files sooner says Save and delete old files, or Delete earlier versions; on a table bucket, Turn on file removal
  or Save and delete files sooner.
- **A line under Environment on the New bucket form says what the answer does.** "A label. It goes in the bucket's
  suggested name and a tag; nothing else changes." With a naming pattern that has no environment in it, the line says
  only the tag.
- **The Express One Zone help line under Bucket kind shows only while Express One Zone is chosen.** It showed for a
  General bucket too. A console that does not follow a field's answer shows no line there.
- **The source no longer names a tool that is not part of the package.** Only comments changed; every command and page works as before.
- **A service that kept running writes what it made into the undo note once the disk works again.** When the disk turned
  read-only or filled up during an apply, the undo note stopped there, and the service later wrote "stopped" in it and raised
  a Needs you item saying more may have been made, though it had made every step and knew it. Now `tw-s3 serve` keeps the
  outcome in memory and writes it into the note at its next look after the disk works again (every ten minutes): each step as
  it went, the result and the way back, with `written_later` and the time. No Needs you item is raised for it, and one raised
  meanwhile goes. A service that was started again in between has lost that memory and says, as before, that more may have been
  made. A command in a terminal has ended by then; its answer says what was made.
- **A damaged file of the tool's own that is nested very deeply no longer stops a command.** A file in the state folder or an
  undo note whose lists sit thousands deep inside each other (a disk fault, a bad edit) could end a command or a page with a
  Python error on Python 3.11 to 3.13, and on Python 3.14 some of these files were read and used. Now every such file nested
  more than 100 deep is treated as any other damaged file, the same on every Python: a state file reads as missing, the size
  history is kept beside the new one, an unfinished copy starts over, and `tw-s3 undo` and `tw-s3 restore --deleted` say the
  note is damaged and change nothing. The tool's own files are at most a quarter as deep.
- **An upload of a file cut shorter just as `tw-s3 put` starts says its real size.** The file's size is now taken from the file as
  it is opened. Before, it was asked a moment earlier: a file cut shorter in between was uploaded at its new length while the
  answer, and `--json`, gave the old size. A file that gets shorter (or changes in any other way) while its parts are being sent
  was already refused, with no file made and no parts left.
- **The check no longer asks a region that cannot answer about a bucket's copies.** Since the check looks at what keeps S3 from
  copying, a bucket that copies to one in an opt-in region that is off for the account had that region asked again for each such
  bucket, and a destination in a region outside the standard ones (AWS China, GovCloud) was asked too and then got a wrong cause
  ("the KMS key is in another region"). Now a region that is off is asked once in a check, and one outside the standard regions
  never; `tw-s3 copy-jobs NAME` and the bucket's page say why the destination was not looked at, and it is no difference.
- **A command you stop with Ctrl-C no longer reads as refused or as an AWS error.** A big `tw-s3 get` stopped with Ctrl-C said
  `Error (refused)`, and other commands said `Error (aws)`. Both now say `Error (stopped)`, and `--json` has `"error": "stopped"`,
  a new value there: a script can tell a stop of your own from a refusal. A command that changed nothing no longer tells you
  to check your sign-in after Ctrl-C; it says to run it again when you are ready. The bytes a download keeps and the exit codes
  are as before (1 for a download that keeps what came, 130 for the others).
- **A setup that was cut off while making the access-log bucket can be finished.** When `tw-s3 setup --log-buckets --apply`
  lost the network after it made the bucket and before its last step, running setup again refused the bucket for good ("exists
  but was not made by this setup"), and the bucket stayed half set up. Setup now tags the bucket right after it makes it, so the
  next run knows it as its own and finishes it. If it was cut off in the one step between making the bucket and its tag, setup
  still leaves the bucket alone, and now says how to go on. Access-log buckets you already have are not changed.
- **A bucket the account's Block Public Access protects is no longer called open.** S3 takes the stricter of the account's
  block and the bucket's. Only the bucket's page counted the account's; now `tw-s3 who`, the Access card, How to access
  (`tw-s3 access`), the access points and the Exposure score do too, so they agree with it. A bucket whose own block is off
  reads "public access blocked" when the account's is on, a statement, ACL grant or access point for anyone is said to be
  stopped, and the bucket passes "Public access blocked" in the score, with a line saying it is the account's block. Scores
  can rise at the next check. Where the account's block cannot be read (run `tw-s3 setup` again for the permission),
  everything reads as before. `who --json` has a new `account_off`, and so has `exposure` in `check --json` for a bucket
  with a switch off. One more small request for `who` and each of these pages; for the check only on a night when a bucket
  has a switch off.
- **A big file that changes while it is uploaded no longer counts as sent.** `tw-s3 put` sends a file over 64 MB in parts.
  When another program wrote to the file meanwhile, S3 could end up with a mix of the file before and after, and the command
  said it was sent. Now it looks at the file again before S3 puts the parts together: when it changed, the command says so, ends
  with exit code 1, and the file in the bucket is as it was. Run it again once nothing writes to the file. A file that only grew
  at its end is still sent as it was when the upload began, with a line saying so.
- **A bucket whose inventory reports do not come no longer reads In sync.** The nightly check and `tw-s3 check` now look at
  this tool's inventory report of each bucket, as the bucket's page does: missing, late or unreadable is a difference named
  `Inventory reports`. The Buckets list says Differs, the check ends with exit code 3, and the bucket's line has the page's
  words with what to do and the date of the last good report. Before, only the bucket's own page said so, when you opened it.
  The check makes one more read request for each managed bucket. A report that is paused, not due yet or that the tool may not
  look at makes no difference.
- **A bucket whose copies fail no longer reads In sync.** The nightly check and `tw-s3 check` now look at what keeps S3 from
  copying a bucket with replication: the role is gone or S3 may not use it, versioning is off at either end, the destination is
  gone, a KMS key does not work or refuses the role, or object lock is on at one end only. Such a bucket is a difference named
  `Replication`: the Buckets list says Differs, the check ends with exit code 3 and names each cause with what to do. Before,
  only the bucket's own page and `tw-s3 copy-jobs` said so. The check makes one more read request for each managed bucket.
  Failed and late counts do not make a difference.
- **The Access card shows access points made by hand on every bucket.** It showed a bucket's access points only while the
  bucket had one made by this tool, so a point somebody made by hand on another bucket, also one whose policy lets anyone in,
  was on the Access points card and in the nightly check but not here. The card now lists them for every bucket, in the same
  words as before. This is one more read of AWS each time the card is opened; no new permission.
- **`tw-s3 --version` and `tw-s3 --help` answer at once.** Both loaded the whole tool before they printed a line, as every
  command does. On a slow machine that was more than a second; it is now about a tenth of that for the version and a fifth for the
  help of the tool or of one command. The words printed are the same. Other commands start as fast as before.
- **tw-s3 works in a plain terminal.** With `LANG=C` or another locale that is not UTF-8, `tw-s3 reads`, `exposure`, `history` and
  `owners` stopped with an internal error, and so did any command that had to show a name with a character the terminal does not
  have. Such a character is now written as a plain one that reads the same ("-" for "·", "e" for "é"), or "?". `--json` is unchanged.
- **Sending the output to `head` or to a full disk no longer looks like a failure of the command.** `tw-s3 check | head -1` ended
  with a Python message and exit code 120, or said AWS could not be reached. A reader that goes away is now not an error: the
  command finishes its work and ends with its own exit code. Output that cannot be written for another reason is said in one line.
- **AWS China, GovCloud and the other separate parts of AWS are named as that.** A region such as cn-north-1 or us-gov-west-1, in
  the settings, in `--region` or on the New bucket form, was called "not an AWS region name". An ARN that starts arn:aws-cn: or
  arn:aws-us-gov: was called a wrong ARN, and a sign-in for such an account went on until AWS refused it with "sign in again".
  Each now says in one line that this part of AWS is kept apart and that tw-s3 works in the standard regions only; the sign-in is
  refused before anything is read. A check still reads every other bucket. A region AWS adds after this release needs no new
  version: it is read, checked and offered like any other. A role ARN of GovCloud in `replication_role_arn`, taken until now, is
  refused too.
- **A size history that cannot be read is kept, not written over.** When `history.json` in the state folder is damaged, the next
  reading starts a new one and the old file stays beside it as `history.damaged.json`. Before, it was replaced without a word.
- **Table buckets whose tags cannot be read are no longer listed as made by hand.** `tw-s3 tables` and the Table buckets page say
  that who made it could not be read, and why. `--json` adds `unread` to such a bucket.
- **Setup says when it cannot read a log bucket's tags.** Before, `tw-s3 setup` said such a bucket "was not made by this setup"
  without knowing. It now says the tags could not be read and that the bucket is left as it is.
- **Setup says when the console's Settings page will not know of a run.** When the state folder cannot be written, `tw-s3 setup`
  ends with a note that the page's role line may be out of date, and why. Setup itself goes on as before.
- **Downloads never write outside the folder asked for.** `tw-s3 get` names the download after the part of the file's name in S3 that
  follows the last slash, so `..` parts and a slash in front never choose the folder. When that part cannot be a plain file's name on
  this computer (`.` or `..`, longer than the computer takes, a zero byte; on Windows also a backslash, a drive letter, a device's name
  such as CON) the download is refused in one line before it starts, and asks for DEST. On Linux a backslash stays part of the one file's
  name, and a line says so. A link, a device or a folder at the file's place is never written through: a link is replaced by the file with
  `--overwrite`, and a line says so. The hidden folder where a big download waits (`.tw-s3-parts`) is used only when it is a real folder
  of yours; a link put there by someone else was followed before. Every download is now readable and writable by you only, big ones too
  (they followed the computer's usual setting before); use chmod to share one.
- **Files and versions with odd dates are listed and counted right.** Some S3 services, and clocks that were wrong, give dates such as 1970 or 2099,
  or none. A date ahead of now is said as "N days ahead of today", where it read "today". A missing date is said as "no date given" and
  comes last; before, `tw-s3 versions` and `old-versions` stopped with an error. Versions of the same second keep the order S3 lists them in.
  `tw-s3 versions --at` no longer guesses when a version has no date: it says so. What a clean-up rule would remove no longer
  counts a version as replaced before it was written, and one without a date counts as new. In `--json`, `days` can be below 0 (a date
  ahead of now), and in `versions` and `old-versions` null (no date).
- **An apply that was stopped is picked up by the next run.** After Ctrl-C, a killed terminal or a machine that went off, run the same
  command again: it says when the earlier run began and after how many steps it stopped, repeats no finished step and makes the rest.
  `tw-s3 apply PLAN` goes on from the plan file for a new bucket (no `--resume` needed) and for changes to a bucket's own settings;
  other plans say which command to run. `tw-s3 new --apply` finishes the same bucket, where it made a second one under a new name. If
  the bucket was changed by something else since, nothing is written over.
- **A big restore or storage class change goes on where it stopped.** Over 5 GB the copy is made in parts. When Ctrl-C, the connection,
  the sign-in or a busy S3 ends it, S3 now keeps the parts it has (they cost storage until then, and the command says so), and the
  same command copies only the rest. Before, it started from the beginning. If S3 had just finished the copy, the next run
  finds it and copies nothing.
- **`tw-s3 restore --deleted` says how far the last run came** when it is run again after a stop. It already left the files that were back.
- **Ctrl-C ends a command in plain words**, with exit code 130, instead of a page of program text.
- **A plan never drops a policy statement it cannot read.** A bucket policy can hold a statement with a condition, or another part, that
  this tool does not know. Granting, revoking, a network rule, an access point, a change, a repair or adopting wrote the policy again
  without it. Now it stays word for word, and the plan names it and what is not read. Where it cannot stay (the policy as a whole cannot be read,
  the statement has one of the tool's own names, or it names a user or role that was deleted, which S3 does not take back), the plan is
  refused before anything changes and says what to put right in the AWS console.
- **Bucket policies are shown more plainly.** `tw-s3 who` and the bucket's pages say what they cannot read in a statement, and "a role that was
  deleted" where S3 shows only an ID. A condition the tool does not know is no longer said to limit no one. A long policy that
  differs is counted on the page ("a policy of 60 statements"), not printed whole.
- **Statements made by hand that a plan takes out are named**, in grant, revoke, network, access point, change and repair plans. Before, only
  adopting a bucket named them. `tw-s3 check --fix-plan` prints this too.
- **A damaged settings file no longer stops `tw-s3` or its service.** When the settings file, or the one the console saves in, is
  empty, half written, has a value of the wrong type or a key that is not a setting, the command and `tw-s3 serve` start with the
  last good copy. One line names the file, the key and where the copy is, and the console says it under Settings > S3. Your file is never
  written over. Before, every command stopped, and an empty file passed for the defaults without a word. A file that never worked
  still stops the command, and `tw-s3 setup`, `uninstall` and `settings --upgrade` still go by the file itself.
- **Tags AWS keeps on a bucket are shown.** AWS and services such as GuardDuty and CloudFormation put tags of their own on a bucket, with
  keys starting `aws:`. The bucket's page and its Change form now list them, and a plan that writes the bucket's tags names them and
  says that they stay as they are and take none of the 50 tags. They were kept before too, but you could not see them here.
- **A tag that is too long is refused with its length.** The message gives S3's limit and how long yours is ("a key is at most 128
  characters and this one has 131"), also for `extra_tags`, `required_tags`, `cost_tags` and `tag_suggestions` in the settings.
- **A bucket is changed by one apply or undo at a time.** Two different plans for one bucket, started together in two terminals or in
  a terminal and the console, could mix their steps: some settings from one, some from the other. Now the second is refused before
  its first step, and the message says what the other change is and when it began. `tw-s3 undo` during another change says the same, where it
  said that the undo file was out of date. Other buckets are not held up.
- **A region that is turned off is said plainly.** Newer AWS regions (opt-in regions, such as me-south-1) are off until an account turns
  them on. `tw-s3 check` now has one line for such a region, with the buckets it holds, and asks it once instead of once for every
  bucket. The console's pages, plans and file commands name the region and say what to do, where they spoke of a sign-in AWS did
  not accept. A new bucket there is refused when you plan it, in the console too.
- **A bucket in an opt-in region is found when S3 does not say where it is.** Its region is then taken from the account's own list.
- **A bad plan or undo file is refused by name, before AWS is asked anything.** `tw-s3 apply`, `undo`, `export --plan-file` and
  `restore --deleted` now name the file and say what is wrong in plain words: it is empty, cut short, edited by hand, from a newer
  version, or for another bucket. Before, a plan cut short was answered with a parser's words ("Expecting ',' delimiter: line 3").
- **`--confirm` with another bucket's name stops `apply` and `undo`.** Where the change needed no name typed back, a wrong name was
  passed over and the file's own bucket was changed.
- **An undo file that gives a name twice is refused**, as a plan file was already, and one whose plan is from a newer version is said to
  be newer, not damaged. `restore --deleted` says when its note names fewer files than were to be deleted.
- **When AWS is too busy, a file command says what was not done and how to go on.** `put`, `restore`, `class` and `rm` said "A read from
  AWS failed" after their last try, also when it was the change itself. Now they say "Nothing was uploaded." (or changed, or deleted),
  how often it was tried, and the whole command to run again. `get` does the same.
- **`tw-s3 rm --folder` tries files again that S3 was too busy for.** S3 can turn down single files of a batch; those were left
  and named as refused. Now only those are sent again, after a wait and three times in all. If S3 is still too busy, the command stops,
  names them, and gives the command for the rest. A file that was deleted is never deleted twice.
- **A change cut short no longer says for sure that the rest was never made.** When the disk turns read-only or fills up during an
  apply, the undo note stops there while the change goes on, and Needs you could say that less was made than was. Now
  Needs you, the undo note and the service's log say that they go by the note, that more may have been made, and to look first.
- **When an apply or setup stops, the message names the step in plain words.** It says "Setting the bucket's access rules failed." where
  it said "PutBucketPolicy failed.". The list of calls under it, `--details` and `--json` still give AWS's name for each call.
- **A bucket policy can no longer stop the service.** A policy with many `*` in one name kept the program busy for good when a
  change to that bucket was previewed, and with it every page and the nightly check.
- **`tw-s3 uninstall --stays-in-aws` leaves nothing out that it knows of.** A setup that stopped partway now has the commands to
  remove what it made, and the roles for files, copies, backups, scanning and the organization are listed when your settings name
  them. A user who may not read the service's notes is told so, instead of "nothing was made there". It also says that `apt remove`
  leaves this computer's key, which can still sign in to AWS until you remove its sign-in there.
- **The README's install part answers what a first reader stumbled on.** It says that the setup code is a little above the end of
  what the install prints, which address to open, where the browser shows the fingerprint, which region to give, that you can install
  before you have an AWS account, and that `tw-s3 setup` is not needed after the setup in your browser.
- **S3's own limits are met before anything is sent.** A restore or storage class change over 5 GB is refused before it starts when
  the file's tags, metadata and headers are together over what S3 takes in one request, or its metadata is over 2 KB; before, only
  the tags were looked at. A folder name too long for S3 (over 1,024 bytes with its slash) is refused in plain words by the
  commands and by the console's Files card, and nothing is asked of S3.
- **A big file that is still being written to uploads cleanly.** `tw-s3 put` sends what was there when it began and says so when
  the file has grown. Before, it went on to the new end, and could pass S3's 10,000 parts half-way.
- When S3 itself says that a name, a file, its metadata or a request's headers are too long or too large, the message says which
  limit it is and what to do.
- **A restore on a bucket with paused versioning looks at every version first.** S3 replaces the version without an ID then, and the
  command refuses that unless you add `--for-good`. In a file with more than 1,000 versions it did not see that version, so the copy
  replaced it for good.
- **Hints for files with thousands of versions work.** Refusals and `rm` now point to `tw-s3 versions NAME KEY`, not to a search of
  one page that such a file could fill. A deleted file with more than 1,000 delete markers on top still gets its restore command.
- **A big download is no longer thrown away when your sign-in runs out.** `tw-s3 get` kept what had come after a network cut, but
  deleted it when AWS said the sign-in had ended or was too busy. Now it keeps it, and carries on from there when run again.
- **When your sign-in ends in the middle of long work, the command says what was done and gives the command that carries on.**
  This is for `put`, `get`, `rm --folder`, `restore` (also with `--deleted`) and `class`. The line to sign in again has your
  own profile, and the command to carry on has your options and settings file. An upload cut before its first part no longer
  speaks of parts left behind. `--json` of `rm --folder` and `restore --deleted` has the command as `carry_on`.
- **An explicit deny is no longer called a missing permission.** When AWS says why it refused, the message names the action and tells
  the two apart: a missing permission (run setup again, or ask for a grant) or a Deny, with where it sits (the bucket's policy, the KMS
  key's policy, an organization's SCP or RCP, a permissions boundary, IAM) and that setup or a grant does not help.
- **A deleted file is said to be deleted.** `get`, `link`, `rm` and `class` of a file whose newest version is a delete marker
  say since when it is deleted and give the command that brings it back, instead of "there is no file". The ID of a delete marker given
  to `get` or `link` is named as one, with the version to take instead. `rm` gives the full restore command, with the version's ID,
  before and after. `rm --folder` says how many files in the folder are deleted already, which it leaves as they are.
- With the apt package, a person's commands work after the pages have saved settings: the service's folder shut everyone
  out of the settings file too. Your own undo notes are now in `/var/lib/tidewater/people/s3`.
- `tw-s3 doctor` no longer suggests a command that fails on a computer with no console.
- The install guide starts with apt and the browser setup, and says first that you need IAM Identity Center. Installing
  from source has its own section.
- On Python 3.14 the service refuses a request nested too deeply in plain words, as on older versions. The limit is now 100
  levels on every Python version.
- Settings nested more than 100 levels deep, in a `TW_S3_` variable, a settings file or the container's setup input, are refused in
  the same plain words on every Python version. Python 3.14 read them, and older versions could end the container's setup with
  an unexpected failure.
- A restore or storage class change over 5 GB keeps the kind of checksum the file has. Before, the copy had a SHA-256 of its parts
  whatever the file had, such as a CRC32 of the whole file.
- When a file is archived, `tw-s3 get`, `link`, `restore` and `class` now say about what restoring that file costs, beside
  how long it takes; before, they said only that S3 charges for it. Moving a file into an archive class says it too.
- A first-steps guide after the install: what each step is for, whether it changes AWS, how you know it worked, and
  what each line of `tw-s3 doctor` means. It covers signing in on a machine without a browser.
- **A bucket whose KMS key is off, being deleted or another account's now says so plainly.** Uploads, downloads, restores,
  class changes and `restore --deleted` say why S3 refused, which state the key is in and what to do (turn it on, cancel its
  deletion, or ask the other account's admin), instead of AWS's code. When S3 gives no reason, a key that does not work is
  named as a possible one. `tw-s3 link` no longer makes a link that cannot open because the file's key is off, and says when
  the key is another account's. Plans on such a bucket (change, adopt, empty, grant and the rest, and a new bucket with the
  region's key) add a note saying the key does not work; grant plans refused by KMS name the key's state. The sample's
  made-up files refuse reads and writes as S3 does when the bucket's key cannot be used.
- **Share link failures about a revoked key or a wrong region are plain and say no link was made.**
  `tw-s3 link` now says when a key was turned off or deleted, a secret or token is no longer accepted, a sign-in has
  run out, or S3 refused the bucket's region, and a refusal over the file's KMS key says no link was made; before these read as
  "your own sign-in may not do that on … ask the bucket's owner" or "the tool's role is missing a permission".
  Wrong `--hours` are refused before any AWS call, and a lower `share_link_max_hours` setting is named in the refusal.
- **A change that has just begun is no longer noted as cut short.** With the computer's clock well behind the date of its files, the
  service could mark a change another command was starting as stopped by a restart, though it was still running. No change in AWS was
  made or lost by this; only the note and the Needs you item were wrong.
- **The commands on a bucket's Files card work as copied.** They name the AWS sign-in that the card's first command makes, in place
  of `YOUR-PROFILE`. Pasting `YOUR-PROFILE` now says what it stands for and what to run. The card also links to the bucket on AWS's
  own website, where you can upload and download in the browser.

## 0.7.0 (2026-12-22)

### Breaking

- **Run `tw-s3 setup` again after upgrading** (a dry run first, then `--apply`), with the same options as before. The
  tool's role needs new permissions for most of the features below, and gives up ones it never used. Until then those
  features say which permission is missing; everything else keeps working. `tw-s3 setup --log-buckets` also updates the
  access-log buckets, for inventory and storage reports.
- **New buckets use Intelligent-Tiering from the first day**, so S3 moves what nobody reads to cheaper storage by
  itself. To keep the old behaviour set `default_storage = "standard"`. Existing buckets are not changed.
- **New buckets get shorter names**, like `crm-dev-use1-a7f3` (project or owner, environment, short region, four random
  characters), without the account number. Say `--project NAME` or `--personal` (the default); `--purpose` is now
  optional and `--description` takes its place. Existing buckets keep their names, and an older `name_pattern` in your
  settings still works.
- **Settings are checked more strictly.** A mistyped region such as `us-eest-1`, a bucket name S3 would refuse and an
  unknown or wrongly typed setting now stop the tool with one line that names the file, the line and the setting. Run
  `tw-s3 settings` once after upgrading to see whether yours needs a correction.
- **A sign-in for the wrong AWS account is refused.** If your settings have a `role_arn`, `tw-s3 setup` and the file
  commands now need a sign-in for that role's account; before, they worked in whatever account you were signed in to.
  Keep one settings file for each account.
- **`tw-s3 delete` in a script needs `--confirm NAME`.** With no terminal to type the bucket name in, it is refused at
  once and nothing is deleted.
- **Only plans the service showed can be applied through it.** `/v1/apply` takes a plan that `/v1/plan` returned in the
  last 7 days; one made or changed elsewhere is refused.
- **A plan is applied once.** `tw-s3 apply` and the console refuse a plan that already made its change, also after the change was
  taken back; make the plan again instead. A script that applies one saved file again and again must plan each time. A new
  bucket that stopped half-way is still finished with `--resume`; on one that was finished, `--resume` is refused too.
- **Refusals and errors read differently.** The command line prints one `Refused: FIELD: WORDS` line for each problem, and
  a wrong command line with `--json` answers with a JSON error document. The exit codes stay 0, 1, 2 and 3. Scripts that
  read the text should read `--json` instead ([docs/json-output.md](docs/json-output.md)).
- **Messages no longer show AWS's own error codes**, like `(AccessDenied)`, on the command line, in a `message` of `--json` and on the
  console. A script that looked for a code in the text should read `--json`, where the code stays in fields of its own: `error` for
  each bucket or call, `code` for each file, and `errors` for each region of `tw-s3 tables list`.
- **`tw-s3 restore` no longer replaces a file's version without an ID where versioning is paused.** While versioning
  is paused, a restored copy takes the place of the file's one version without an ID (`null`) for good. When that
  version holds bytes the restore now stops, names it (the file as it is now, or an older version, with date and size)
  and changes nothing; add `--for-good` to restore anyway. `restore --deleted` leaves such a file and names it.
- **Needs tidewater-toolkit 0.7** (any 0.7 version, not 0.8). Installing the tool brings the right one; only a machine
  that keeps its own copy of the toolkit has something to do. The new Overview needs Tidewater console
  0.1.0-375f446 or later (`overview_d = false` brings back the earlier one).

### Added

- **When unfinished uploads go, or that they never will.** `tw-s3 uploads` now reads the bucket's own rules and says for each
  upload when S3 clears it, or that no rule does and its parts are charged until someone clears them, with what to do.
  `--json` has `rules_now`, `clears_at` and `overdue`. The Clean-up plan names the buckets where unfinished uploads cost the most.
- **Buckets with MFA delete on show it and refuse what needs the root user's MFA code.** The bucket page and `tw-s3 check`
  say when MFA delete is on. Plans that would delete object versions (emptying, lifecycle expiry changes) or change
  versioning now stop before any call and say plainly that they need the root MFA step; so does applying a saved plan
  if MFA delete was turned on since. `tw-s3 rm --for-good` while versioning is paused says the same. The tool never
  prompts for an MFA code.
- **See how a one-time copy is going.** `tw-s3 copy-jobs NAME` and the bucket page's One-time copy line say whether a copy
  started with `tw-s3 replicate --existing` runs, stopped part way and why, waits for a yes or finished, with the files copied and
  failed, and what to do when there is no report. A second copy to the same place is refused while one runs or waits, and a
  plan after one that ended says what it did and that the next is charged again. Run `tw-s3 setup` again: the tool's role needs
  `s3:ListJobs` and `s3:DescribeJob` (read only), and until then these places say so.
- **A new bucket's name is checked before anything is made.** `tw-s3 new` (also without `--apply`), `tw-s3 apply` and
  the console's New bucket form say plainly when the name is one you already have, one another AWS account has, or one
  the tool deleted less than an hour ago in another region, and make nothing. When S3 still refuses the name at its first
  step, the words say why (taken, or not freed yet after a delete) instead of "AWS was busy".

- **Every AWS refusal keeps its request ID and time for a support case.** When AWS refuses or fails a call, the error
  line stays as it was and a second line under it says "For a support case: AWS request ID …, extended request ID …,
  … UTC." With `--json`, error documents and apply results add `details` (that line) and `support` (`request_id`,
  `extended_request_id`, `at`); the refused call's row in `calls` has `support` too. The console service's error
  answers carry the same two fields. Nothing is added when AWS gave no answer (no network) or for the tool's own refusals.
- **A storage class plan says when the copy goes in parts.** For a file over 5 GB, `tw-s3 class` without `--apply` says
  that S3 copies it in parts, how many and how large, with the exact bytes (a file a few bytes over 5 GB also reads
  "5.0 GB"), and that a stop part-way leaves the file as it was. `tw-s3 class --json` and `tw-s3 restore --json` give the
  number in `parts`: 1 for one copy, up to and including exactly 5 GB.

- **Object metadata is shown and kept through every copy.** `tw-s3 files --metadata` shows each file's (and, with
  `--versions`, each version's) content type, content encoding, cache control and user metadata as S3 keeps them; user
  metadata keys are shown in lower case and values keep their case (a value with accents comes from S3 encoded, as
  `=?UTF-8?Q?caf=C3=A9?=`, and is shown and copied as that text). It shares the one
  metadata request with `--encryption`, `--object-lock` and `--replication`. `restore`, `restore --deleted` and `class`
  keep all of a file's content headers and user metadata, including a copy over 5 GB made in parts and metadata at S3's
  2 KB limit. New optional `--json` key in `files`: `metadata` (with `content_type`, `content_encoding`,
  `cache_control`, `user_metadata`; null for a delete marker or when it could not be read).
- **Big downloads come in byte ranges and go on after a cut.** `tw-s3 get` fetches files over 16 MB in byte-range parts and
  carries on from the next byte when a connection drops. A download that stops keeps the bytes received so far in a hidden
  `.tw-s3-parts` folder beside the destination; running the same command again goes on from there. If the file in the bucket
  is written over between parts, it stops and says the file changed, keeping nothing mixed; a partial download from before
  whose file changed is dropped and the download starts again. `tw-s3 get --json` has an optional `notes` list saying when
  it was carried on or started again after the file changed.
- **Files that belong to another account are marked.** Where a bucket has ACLs on, `tw-s3 files` says which files another account owns,
  and a refused `get`, `link`, `restore` or `class` says that this is why and what to do; it told you to ask the bucket's owner. `tw-s3 rm`
  can delete such a file; it was refused. New `--json` keys in `files`: `acls_on`, and where ACLs are on `other_owner` and
  `mixed_owners`.
- **Every plan that switches ACLs off says what that does**: whose access ends, that files other accounts uploaded become yours, and
  which uploads S3 then refuses. Only adopt plans named the access that ends. Grant and replication plans, and `tw-s3 who`, say
  which files they do not reach while ACLs are on.
- **Plans say when archived files need a restore first**: files in Glacier Flexible Retrieval or Deep Archive cannot be copied to
  another bucket or backed up as they are. `tw-s3 replicate --existing` and `tw-s3 backup` plans now say how much is archived, how
  long a restore takes, what it costs, how many days the restored copy lasts and what to do then. The price of a backup no longer
  counts archived files. Plans that change storage moves say that files archived already stay so, and replication plans that store
  the copies in an archive class say what reading one takes.
- **Who pays, in listings and replication plans**: `tw-s3 files` says when your bucket is Requester Pays, and a
  `tw-s3 replicate` plan says which account pays for the copies. A plan to another account warns that S3 does not copy to a
  Requester Pays bucket there.
- **Read another account's Requester Pays bucket, if you agree to pay**: add `--agree-to-pay OWNER` (the account that owns the
  bucket) to `tw-s3 files` or `tw-s3 get`. Your account is charged for that one command, and the answer says whether it was.
  Without it the command is refused as before, and the refusal now names the option.
- **What old versions cost, oldest first, and the rule that would trim them**: `tw-s3 old-versions NAME` adds up what replaced and
  deleted files still cost a month, by age, names the oldest, and says what a clean-up rule would remove at S3's next daily run and
  in 30 days, next to the rules the bucket has. `--days N` tries another number of days; nothing is saved. On the Overview, **See
  the clean-up plan** now also names the buckets whose old versions cost the most.
- **A plan that changes lifecycle rules says what the next 30 days bring, before you save it**: how much moves to cheaper storage or
  expires, what the moves cost once, and what storage costs less a month. The numbers are upper limits from the bucket's daily
  sizes. Add `--count-files` to `tw-s3 storage` or `tw-s3 change` to count instead, file by file on your own sign-in: it also
  gives the old versions removed for good, early-delete fees, and what the rules you have now would do in the same days.
- **The bucket page says why a bucket is or is not public**: a Public line has the answer, and one line each names the account's
  Block Public Access, the bucket's, the bucket policy and the bucket ACL, with what lets anyone in and which block stops it.
  Before, the page did not look at the account's block, so a bucket it protects could read as open to anyone. Run `tw-s3 setup`
  again: the tool's role needs `s3:GetAccountPublicAccessBlock` (read only), and until then that line says it could not be read.
- **Move one file to another storage class**: `tw-s3 class NAME KEY CLASS` says first what it means: the minimum days and the
  early-delete fee, what the old class still charges, that a file in Glacier Flexible Retrieval or Deep Archive cannot be opened until it
  is restored and how long that takes, the price before and after, and the command that undoes it. It changes the file only with
  `--apply`. Plans for a whole bucket (`tw-s3 storage`) now show the minimum days and fees before the saving, and their undo note
  says that files S3 has moved already stay where they are, and how to move one back.
- **Inventory reports that do not come are named on the bucket page**: a new Inventory reports line says when this tool's
  report is missing, late or unreadable, with what to do, and the date of the last good one, which is kept when the
  reports are gone. Before, the page showed the schedule as if all was well. Needs `tw-s3 setup` again: the role may then list the
  reports and read their manifests, never the lists of your files.
- **Uploads are compared with what S3 keeps**: after `tw-s3 put` the SHA-256 S3 says it keeps is compared with your
  file's, for small files and for each part of large ones. When they differ, or the bytes were damaged on their way, the command
  says so in plain words, says what is in the bucket now, and exits with 1. Before, a small file was not compared, and a
  large one that differed did not say that the wrong file was already in the bucket. `tw-s3 put --json` says what was
  compared as `checked`.
- **CORS rules that are too wide are named**: the bucket page has a "CORS too wide" line, and `tw-s3 check` a CORS line under the
  bucket, when any website may send sign-in details, when any website may send PUT, POST or DELETE, or when a named website may
  send POST or DELETE. They do not count as differences, so the check's exit code stays the same. `tw-s3 check --json` has
  them as `cors`.
- **Bucket policies near S3's 20 KB limit**: `tw-s3 who`, the bucket page and the Access card show how big the bucket's
  policy is. From 16 KB on they say which grants or statements to merge and what each saves, and so does a plan that adds
  to the policy. A plan that would pass the limit is refused with the same list, where before it said only that the policy was
  too big. This covers access points and the access-log bucket too, where S3 itself refused part-way through an apply.
  `tw-s3 who --json` has the size as `policy_bytes`.
- **Object lock says what it means**: the bucket page and `tw-s3 files --object-lock` say in words who can get past
  governance mode and that nobody can get past compliance mode, and what a legal hold does. Emptying a locked bucket warns
  that a version under a legal hold stays. The undo note of an apply that set a lock says what cannot be undone, and for how
  long. A retention shorter than the bucket's lock is refused with the number of days to keep.
- **Replication problems are named on the bucket page**, with what to do: the role S3 copies with is gone or S3 may not use
  it, versioning is off here or at the destination, the destination is gone, or the KMS key for the copies is in another
  region or does not work. Before, the page showed the rule as if all was well while every copy failed. A **Failed
  copies** line counts the last 7 days for rules with S3 replication metrics on. Run `tw-s3 setup` again: the tool's role needs
  `iam:GetRole` on the replication role, and until then the page says that it could not look at that role.
- **KMS key problems are named**: when a bucket's KMS key is turned off, being deleted, gone, in another region or another AWS
  account's, the bucket page and `tw-s3 check` say so in plain words, with the day of a deletion and the AWS command that
  stops it. Before, such a bucket read "As the recipe says", and one with access grants on a key being deleted could not be
  checked at all. `tw-s3 check` now exits with 3 for such a bucket. A repair plan says when the key it leads to does not work.
- **Lifecycle rules that conflict are named, with the fix**: storage moves for overlapping folders, a move after its folder's
  files expire, and a folder listed twice or inside another are refused with both rules and their days in the words;
  before, some named neither. The Storage card and `tw-s3 storage NAME` have a Conflict line for each two rules on the bucket
  that contradict each other, such as one made by hand that keeps a folder longer than the bucket keeps anything.
- **Restores explain delete markers and missing versions**: `tw-s3 restore` with the ID of a delete marker, or one that is
  not there, says which of the two it is and gives the command for the newest older version, or says why there is none.
  Where versioning is paused, the undo line now says what the copy replaced for good, and a file that had been deleted
  gets a way back too. `tw-s3 restore --deleted` says the same for a folder, and which files came back without their
  tags; new `--json` key `notes` there.
- **Restores say how far they are and how to undo them**: a `tw-s3 restore` of a version over 5 GB says every 15 seconds or so
  how much is copied. Every restore ends with the command that brings back what was there before, or says that there is
  no way back; with `--json` it is in `notes`. A file encrypted with a key its uploader keeps (SSE-C), and a directory bucket,
  are refused with the reason; before, the first was called a sign-in problem.
- **Delete a whole folder, and take it back**: `tw-s3 rm NAME FOLDER --folder` deletes every file in a folder after its name is
  typed back, and names each file S3 refused or gave no clear answer for, with the reason. It writes an undo note of
  every file, and `tw-s3 restore NAME --deleted NOTE` brings them all back. Only where versioning is on, as it is on every
  bucket the tool makes.
- **Big uploads go on after a cut**: when the connection, the sign-in or Ctrl-C ends a large `tw-s3 put`, S3 keeps the parts
  it has, and the command says how much that is and gives the line that carries on. `--resume` compares each part with your
  file and sends only the rest. Before, the parts were thrown away and the upload began again. New `--json` key
  `resumed_parts`.
- **Abandoned uploads and their cost**: `tw-s3 uploads NAME` lists the uploads that were never finished, which no list of
  files shows, with their size, age and monthly cost.
- **The size of the parts**: `tw-s3 put --part-size MB`. A size or a file S3 does not take is refused before anything is
  sent, with the size that fits. Files up to 48.8 TB are taken; before, up to 5 TB.
- **Requester Pays and transfer acceleration are shown** on the bucket page, with who pays for what. When S3 refuses
  `tw-s3 get` or `tw-s3 files` and the bucket may belong to another account, the refusal explains Requester Pays and gives the
  AWS command that agrees to pay; tw-s3 never agrees for you. The tool's role needs the read permissions
  `s3:GetBucketRequestPayment` and `s3:GetAccelerateConfiguration`; until `tw-s3 setup` adds them, the two lines say so.
- **Object ownership and old ACL grants are shown**: the bucket page says whether ACLs, S3's old permissions, are on and who
  owns uploaded files. Where they are on, `tw-s3 who`, `tw-s3 access` and the bucket's cards list each grant in the bucket's
  ACL, and one to everyone is called open to anyone unless Block Public Access stops it. It also lowers the Exposure
  score, and the adopt plan names the grants S3 wants removed first. New `--json` key `object_ownership` in `who`. The
  tool's role needs the read permission `s3:GetBucketAcl`; until `tw-s3 setup` adds it, the list says the ACL could not be read.
- **Access points say who gets in and from where**: `tw-s3 access-point NAME list` and the Access points card name the VPC of
  every VPC-only point (it was missing for points made by hand), explain what its network means, and show the policy of
  a point made or changed by hand in words. A point whose policy lets anyone in, or anyone in its VPC, is marked, also by the check.
  They also say when the bucket's own network rule leaves nobody a way through a point. One point that cannot be read no longer
  hides the others. New `--json` keys `allows`, `anyone` and `bucket_network`.
- Share links explain when a sign-in can cut the requested time short and how to fix a clock that
  makes a new link fail or expire early.
- **Share links know your kind of sign-in**: when a sign-in does not say when it ends, `tw-s3 link` goes by the longest AWS
  allows (12 hours for SSO or a role, 36 for a user's temporary keys) and gives that as the link's end; before, it could
  say 7 days. With a permanent access key it says the link works for its full time. Asking for more than 7 days is
  refused with the reason.
- **Lifecycle rules in words**: the Storage card and `tw-s3 storage NAME` list every rule S3 has for the bucket, which files it
  covers and what it does, and mark one that is switched off or was made, changed or removed by hand. The check says
  which rules differ, and a plan says what each rule it changes or removes did before.
- **Settings files from earlier versions load.** Settings this version no longer has are left out and named in one line,
  instead of stopping every command. `tw-s3 settings --upgrade` shows those lines, and with `--apply` turns them into
  comments after making a copy of the file beside it.
- **Archived files say so**: `tw-s3 files` and the Files card mark files in Glacier Flexible Retrieval and Glacier Deep
  Archive as archived, being restored, or restored and until when (new `--json` key `archive`). `tw-s3 get`, `link` and
  `restore` name where the file is archived, also in Intelligent-Tiering's archive tiers, how long a restore from the
  archive takes and the command for it. `link` used to hand out a link that could not work.
- **Wildcards in CORS rules are pointed out**: the bucket page and the plan say in words what each one lets in (any website,
  any website under example.com, any port), and the page warns about it. A bucket with many rules shows the first few, those with
  wildcards first, and how many more there are.
- **Event notifications on the bucket page**: what is sent to which queue, topic or function and for which files, also for
  notifications made by hand. A target that no longer exists is marked, with what to do, and a plan says when S3 will refuse
  it because another target of the bucket is gone.
- **Archive tiers say which files and what it means**: the bucket page names the folder, start of a name and tags of each
  Intelligent-Tiering configuration, also those made or changed by hand, how long a restore takes, and when the bucket's storage
  moves leave nothing to archive. `tw-s3 tiering NAME off` says what goes on archiving afterwards, and a plan says what it
  replaces. `tw-s3 undo` no longer turns on tiers that were paused or only for some tags: it refuses and says why.
- **Whether each file was copied**: `tw-s3 files NAME --replication` (also with `--versions`) shows which files S3 Replication
  copied, which wait, which failed and which no rule covers, and says what to do about failed ones. The bucket page now shows
  a rule's tags (a rule for tagged files looked like one for the whole bucket), shortens long lists of rules, and warns when
  all rules are paused or files encrypted with a KMS key are left out.
- `tw-s3 files --object-lock` shows retention and legal holds, including older versions with `--versions`.
  `rm` and `restore` explain how protection stays with the original version.
- **How each file is encrypted**: `tw-s3 files NAME --encryption` (also with `--versions`) shows it for every file: S3
  managed, a KMS key and which one, dual-layer KMS, a key its uploader keeps, or not encrypted.
- **Restore versions over 5 GB**: `tw-s3 restore` now copies them in parts inside S3, with their headers, metadata, tags and
  storage class; before, it refused them. If a part fails, the file stays as it was, the copied parts are cleared and
  the command says so. `tw-s3 restore --json` has a new key, `notes`.
- **A new Overview**: total size over 7, 30 or 90 days with the recipe check beside it, then six cards: files, the month's
  cost forecast against your budget, possible saving, changes in 24 hours, access and drifted buckets. Access opens the
  Exposure score; Drifted opens each bucket's repair plan and the forgotten buckets. Below are storage by class, hidden
  cost with its plans, the top buckets by size, growth or cost, requests and errors, the last 24 hours, charts over time
  and a monthly history. `overview_needs_you = false` shows four large tiles instead.
- **Buckets, Regions and Tables look like the Overview**: the same header and cards above each list. Each bucket's row has a
  chip, In sync or Differs from the recipe, its size, what it is for, its owner, environment and region, and Repair bucket
  when it differs, which shows the plan and asks first. Regions shows storage by region. Table buckets can be filtered by
  environment and owner too. Needs Tidewater console 0.1.0-375f446 or later; `overview_needs_you = false` shows plain rows.
- **What is still missing**: `tw-s3 doctor` looks at the AWS CLI, your sign-in, the settings, the tool's role, keys, log
  buckets, the console and the nightly check, and gives the next step for each. It changes nothing. `tw-s3` on its own
  now says where to start, and a missing sign-in or settings file says what to do the first time.
- **Every error explained**: [docs/errors.md](docs/errors.md) lists every refusal and error the tool can show, with what
  it means and how to fix it.
- **Schema files for scripts and consoles**: every `--json` output, console page and service answer has a JSON Schema
  file in [schemas/](schemas/README.md), and each release's real outputs are tested against them.
- **Undo**: every apply writes an undo file before its first change. `tw-s3 undo FILE` plans the way back, shows it, and
  makes it only with `--apply`. It never makes a bucket less safe, and says so when there is no way back.
- **A restart half-way through is found.** If the service stops while it applies a plan or reads the storage numbers, it
  says so when it starts again: what was made, what may have been made and what never was, in Needs you and on the
  bucket's page. Nothing is repeated by itself; you plan again to finish, or undo it. A new bucket is never made twice.
- **The right account, always**: `account_id` in the settings names the AWS account they are for. Signed in to another
  one, every command and page that uses AWS stops before it reads or changes anything, and says what to fix.
- **Save money**: `tw-s3 tips` and the Overview point out rarely read files in Standard storage, old versions piling up
  and paid request numbers left on. Each tip opens as a plan for that one bucket with the possible monthly saving.
- **Storage card** on every bucket page, and `tw-s3 storage`: pick a preset, Intelligent-Tiering or your own steps, for
  the whole bucket or one folder. The plan shows the most you could save, the cost of moving and the catches.
- **Hidden cost**: setup turns on S3's free daily storage report, which shows what old versions and unfinished uploads
  cost in each bucket. Turn it off with `storage_lens_report = false`.
- **Forgotten buckets**: `tw-s3 reads` and the Overview show when each bucket was last read and what the ones nobody
  reads cost. Only counts and dates are kept, never file names or who read them.
- **Exposure score**: `tw-s3 exposure` and the Overview give one score out of 100 for how well your buckets are closed
  to outsiders, and say what lowers it.
- **History by month**: `tw-s3 history` and the Overview show size, files and cost at the end of each month, next to the
  same month a year before.
- **Changes made outside Tidewater** show in amber in recent activity, read from AWS's free CloudTrail history. Who made
  them is not kept.
- **Access card** on every bucket page: see who can reach the bucket, add a person, a group or a role (read, read and
  write, or admin, for the whole bucket or one folder) and remove them. It also works on buckets with their own KMS key.
- **Groups as one grant**: with `group_grants` on and a sign-in role picked for each group in Settings > S3, people who
  join a group get its access and people who leave lose it. Off by default.
- **Who can reach it**: `tw-s3 who NAME` lists everyone with access, from the tool's grants, the bucket's own policy and
  IAM Access Analyzer.
- **How to access**: `tw-s3 access NAME` and a card in the console give the addresses and commands to copy, with a link to
  the bucket in the AWS console.
- **Files and share links**: `tw-s3 files`, `get`, `put`, `link`, `rm` and `restore` work on files with your own AWS
  sign-in, never with the tool's role. Share links last 24 hours unless you say otherwise, at most 7 days. Deleted
  files can be brought back.
- **Delete for good where nothing is kept**: in a bucket with versioning off or paused, `tw-s3 rm --for-good` deletes a
  file that cannot be brought back, after its name is typed back. Without the option `rm` still stops there, and now
  names it.
- **Browse a bucket as a drive**: a [guide](docs/drive-mapping.md) to read-only drives on Windows and macOS with rclone.
- **Access points**: `tw-s3 access-point` gives an app its own door to a bucket, limited to one folder and, if you want,
  to one private network.
- **Network-only access**: `tw-s3 network NAME only` refuses requests that do not come from the private networks you
  name. `network_default` does it for new buckets.
- **Object lock**: keep files from being changed or deleted for a number of days, on a new bucket
  (`tw-s3 new --object-lock`) or an existing one (`tw-s3 lock`). It can never be turned off again, so the bucket name is
  typed back.
- **Malware scanning of uploads**: `tw-s3 scan NAME on` has Amazon GuardDuty scan new files, for the whole bucket or one
  folder. The plan shows the cost.
- **Replication**: `tw-s3 replicate` copies new files to another managed bucket, in any region or in an account you list;
  `--existing` also copies what is already there.
- **Archive tiers and inventory reports**: `tw-s3 tiering` turns on Intelligent-Tiering's archive tiers, and
  `tw-s3 inventory` sends a daily or weekly list of a bucket's files to the access-log bucket.
- **Browser access (CORS)**: `tw-s3 cors` lets the websites you name read from or upload to a bucket.
- **Size alerts**: `tw-s3 limit NAME GB` warns on the Overview and in Needs you when a bucket grows past its limit.
  Nothing is blocked.
- **Empty a bucket**: `tw-s3 empty NAME` has S3 remove everything in it, old versions included; `--stop` stops it. The
  bucket name is typed back.
- **Directory buckets** (S3 Express One Zone): `tw-s3 new --kind express --zone ZONE_ID` makes very fast storage in one
  Availability Zone. Losing that zone can make the data unavailable, and no old versions are kept.
- **Table buckets** (S3 Tables): `tw-s3 tables` and the Tables tab make and look after buckets of Apache Iceberg tables
  for Athena, Redshift and EMR.
- **Export**: `tw-s3 export` writes a managed bucket's settings as OpenTofu, Terraform or CloudFormation files.
- **All accounts from AWS Organizations**: the All accounts tab can read the account list itself, through a read-only
  role, instead of a list in your settings.
- **Owners**: pick a bucket's owner from a searchable list of people and groups, optionally read from IAM Identity
  Center. `tw-s3 owners` lists them, and `tw-s3 change NAME --owner` changes one.
- **Tags of your own** on new and existing buckets, with required keys and allowed values from the rules file every
  Tidewater tool shares. `tw-s3 setup --cost-tags` shows them on the AWS bill.
- **Shared bucket naming**: one naming file sets the name pattern for every Tidewater tool; the console's Settings > Naming
  edits it.
- **Settings > S3 in the console**: most settings can be read and changed there. A change that touches AWS waits for your
  yes. Every setting is explained in [docs/settings.md](docs/settings.md).
- **Search and filters** on the Buckets list: by status, environment, region and owner.
- **Sample mode**: `tw-s3 serve --sample` shows every page with made-up data and no AWS account.
- **S3-compatible storage for development**: `endpoint_url` points the tool at LocalStack instead of AWS.
- **Uninstall list**: `tw-s3 uninstall` lists everything setup and install made and the commands that remove it, in a safe
  order. It removes nothing itself.
- **Install on Linux, macOS or Windows**, with a quick start for a home account, in the [README](README.md#install).
- **Help with examples**: `tw-s3 COMMAND --help` starts with one plain line on what the command does, describes every
  option, and ends with examples to copy. Put your own bucket names in.

### Fixed

- An error that names a file's version or a KMS key shows its ID whole. When the ID happened to end in twelve digits, that
  part was hidden as if it were an account number.
- **CORS rules S3 would refuse are named plainly.** When a bucket's CORS rules read back name a method S3 does not take
  (only GET, PUT, HEAD, POST and DELETE are), an empty header or one with more than one `*`, the bucket page's CORS line,
  its **CORS too wide** line and `tw-s3 check` say so instead of showing a blank or a bare method name. A rule with an
  empty origin reads "no website". The sample's stand-in AWS now refuses the CORS rules S3 refuses: more than 100 rules,
  an empty rule list, methods outside S3's five, more than one `*` in an origin or header, empty parts, an ID over 255
  characters and a negative cache time; a refused change leaves the bucket's old rules.
- **Tags at S3's limits are refused with clear words instead of by S3 part-way through.** A restore or storage-class change
  of a file over 5 GB now stops before copying anything when the file has more than 10 tags, a tag S3 does not take, or
  tags too long for S3's 8 KB of request headers once encoded; it says what is wrong and what to do. A new bucket with more
  than 50 tags (including `extra_tags`) is refused before your AWS sign-in is looked up. `extra_tags` values are counted as
  S3 counts them (UTF-16) and tag keys in settings may use letters of any script and the signs S3 takes.
- **The sample's stand-in AWS checks tags as S3 does**: bucket tags and file tags are kept or refused at S3's 50 and 10
  tag counts, key and value lengths, characters, empty values and duplicate keys, and a restored file's tags are kept
  in the sample too.
- **Unfinished uploads whose size cannot be read** no longer add up to $0: the total says the cost is not known. A list of more
  than one page now works for directory buckets too.
- **Object lock and legal holds: what is blocked, and until when.** `rm`, `restore` and `class` now say that only deleting the
  protected version for good is blocked, for clean-up rules too, and what ends that: its retention, someone removing the
  hold, or both. `restore` says which lock the new copy got, as a legal hold never moves to a copy; `restore --deleted` counts
  the files this concerns.
- **No plan removes old versions without saying so.** Adopting a bucket, repairing one and any other change that starts to remove
  old versions, or removes them sooner than the bucket's own rules do, now says that they go for good, that those in the
  bucket already go too from S3's next daily run on, and which command shows them first. Before, only a shorter
  `--old-version-days` said it. The undo steps say that what S3 removed by then does not come back.
- **`--count-files` says when, and counts delete markers.** Old versions that go are split into those that go at S3's next
  daily run and the days on which the rest go. Delete markers a rule removes were left out of the count.
- **Plans name locks they left out.** Emptying a bucket whose object lock was turned on by hand, and a change that keeps files
  or old versions for less time on a locked bucket, now say that locked and held versions stay. A plan that turns object
  lock on names legal holds.
- **A setting of the wrong kind says how to write it.** The words now show the right form and what was given, like
  "serve_port must be a whole number, like serve_port = 30 (no quotes); it is text", for a settings file and for `TW_S3_`
  variables.
- **A sign-in refused over the time is named as the clock** also when AWS's answer has no date. Before, it could say that
  AWS did not know the sign-in's key.
- **Trying a one-time copy again starts a new one.** From the second retry of the same `tw-s3 replicate --existing` on, S3
  could answer with the earlier, ended copy: the tool said it had started and nothing was copied. The plan now asks for a new one.
- **Deleting a bucket says what is in the way and what to do first.** `tw-s3 delete`, a saved plan and the console now refuse a
  bucket that is still in use, with the command that ends each use: access points, backups, malware scanning, another bucket
  that copies to it, or access logs the settings send to it. Before, the delete went through and left some of these behind, with
  no way to turn them off with the tool. A bucket that is not empty says when only old versions of deleted files are left, when
  S3 is still emptying it, and how object lock and legal holds keep it.

- **A folder named after an option works on Python 3.11.** `tw-s3 files BUCKET --json FOLDER` (any option before the
  folder) was refused with "unrecognized arguments" on Python 3.11; options and words may now come in any order on
  every supported Python.
- **A broken request to `tw-s3 serve` gets a readable error on every Python.** A garbled request line (no method,
  an unknown HTTP version, stray bytes) was answered with a bare body and no status line on the Python builds many
  people run, so a client could not tell it was an error. It is now a plain 400 with its headers everywhere.
- **tw-s3 never uses S3's accelerated address, even when your AWS profile asks for it.** A profile whose `s3` section
  sets `use_accelerate_endpoint = true` made `tw-s3 get`, `put`, `files` and share links go through
  `NAME.s3-accelerate.amazonaws.com`: charged extra per GB, refused by S3 for a bucket without acceleration, and failing
  for a bucket whose name has dots. They now always use the bucket's usual address, as do the tool's own reads.
- **Transfer acceleration on the bucket page says when a bucket cannot have it**: "not available" for a name with dots,
  a directory bucket, or a region where AWS does not offer it (AWS GovCloud (US), China), with why and without asking S3.
  When it is on, the page says that tw-s3's own downloads, uploads and share links cost as usual. `tw-s3 adopt` says
  when acceleration is on and that it is left as it is.
- **Replication plans to another account say plainly what S3 will refuse.** A bucket of another account named without
  `--account` is refused with how to ask for it, and a bucket of this account named with `--account` is refused (S3 would
  have failed every copy). A copy to another account says that bucket needs versioning on, and with `--existing` that the
  grant must come first, as S3 stops the one-time copy when every file fails. A KMS bucket to another account is still
  refused, now saying why and what to do instead. A destination's KMS key in another region is refused before the rule is
  set; one of another account is named. The plan says when copies keep S3-managed keys though the destination has a KMS
  key, that files uploaded with a KMS key of their own are skipped, and with ACLs on that the one-time copy can stop.

- **Buckets with versioning paused are handled as S3 handles them.** `tw-s3 rm` deletes a file whose every version has
  an ID of its own (only a delete marker is added, nothing is lost) instead of refusing it, and says so; where the delete
  would replace a version without an ID, the refusal and the `--for-good` line name that version instead of "any
  version". `tw-s3 class` names the version without an ID the copy would replace, or says none is lost.
  `tw-s3 files --versions` explains versions shown as `null`; `tw-s3 old-versions` says when versioning is paused
  or off (`--json` adds `versioning`); `tw-s3 restore --json` adds `replaced_without_id`. `tw-s3 empty` on a
  bucket whose versioning was paused or turned off by hand says that the plan turns it on again.

- **A notification to a queue, topic or function that does not let S3 send to it now says so.** S3 sends a test message
  when notifications are saved and refuses the change when the destination's own policy does not allow S3; `tw-s3 notify`
  said only that AWS did not accept a value. The plan now says the destination must let S3 (`s3.amazonaws.com`) send to
  it, and a refusal says what to add.
- **Files encrypted with a key their uploader keeps (SSE-C) get plain words, never S3's bare error.** `tw-s3 get`
  says the key is needed, keeps nothing and gives the AWS CLI command for whoever has the key; `link` makes no link
  that could not open; `class` (with or without `--apply`) and `restore` change nothing and say how the key's holder
  can do it; a copy in parts stops with the same reason and no parts left. `rm` deletes such a file (it failed with
  S3's error) and no longer offers a restore that cannot work. `tw-s3 files --metadata`, `--object-lock` and
  `--replication` say why such a file's details are missing (it said your sign-in might not read it).

- **Files of a terabyte or more read in TB** (`5.0 TB`), not in thousands of GB, in `tw-s3 files`, plans and messages.

- **The refusal of a file over S3's largest (48.8 TB) gives the exact bytes** and how many are too many.

- **Folders that look like paths are listed, counted and deleted as S3 keeps them.** A prefix with two slashes (`a//b`),
  a dot segment (`a/./b`, `a/../b`) or a slash in front is matched literally: nothing inside a name is tidied away. A slash or
  slashes in front are dropped one at a time only while the bucket has no such folder, or no such unfinished upload for
  `tw-s3 uploads`. `tw-s3 files`, `old-versions`, `uploads`, `rm --folder` with its preview and undo note, `restore --deleted`
  and the console's Files card all use the name as typed. `rm --folder /` clears only names starting with a slash (and is still
  refused as the whole bucket when the bucket has none), and a folder whose files are deleted already no longer falls back to
  another folder with the same name without the slash. The made-up files behind sample mode now list with any delimiter, not
  only `/`.
- **An apply that S3 would refuse because of an old ACL grant stops before its first call** and names the grant to remove. It made the
  calls before that one and then ended with "the reason is not one tw-s3 knows".
- **AWS's own account that delivers its content network's logs is named** in the bucket's ACL, and no longer lowers the Exposure score
  as another account.
- **A downloaded file that was uploaded in parts is really compared.** `tw-s3 get` said "S3 checked each part on the way out" and
  kept the file without comparing it. It now compares the SHA-256 S3 keeps for the parts, and keeps nothing when it differs. When S3
  gives nothing that can be compared, it says that only the length was checked (`checked` is `length` in `--json`).
- **A damaged download is named as that** on a real sign-in too; it ended with "the reason is not one tw-s3 knows".
- **A restore or class change of a file over 5 GB is compared with the parts S3 copied.** When S3 keeps another SHA-256 for the copy,
  the command says not to use it, gives the way back and exits with 1. A different ETag alone never counts as a difference.
- **`tw-s3 old-versions` works on your own sign-in.** It stopped with "not on this tool's list of allowed calls" on every real
  bucket, as the read of the bucket's clean-up rules was missing from that list. Only sample mode worked.
- **Folder markers are said for what they are.** A folder marker is an empty file such as `reports/`, which the S3 console makes for
  a new folder. `tw-s3 files --versions` now lists it, so a deleted one can be restored. `tw-s3 rm NAME reports/` says that the
  files in the folder stay and names `--folder`. `rm --folder` says how many of its files are markers, which the list does not count.
- **A file with content whose name ends in a slash is no longer hidden** from `tw-s3 files` and the Files card, and `tw-s3 get` can
  save it when you give a file name.
- **Plans count empty files.** For a bucket with only empty files, the 30-day note on an expiry rule said nothing was there to expire.
  With `--count-files` a plan also says how many folder markers expire, as an empty folder then no longer shows.
- **A bucket left with only empty files shows 0 B** on the Overview once S3 stops giving its size; it kept its last size and cost.
- **`tw-s3 undo` brings a removed tag back exactly as it was.** A key or value with spaces at its ends came back without them, as
  another tag, and a tag of another tool starting with `Tw` could be removed but not brought back.
- **`tw-s3 change --remove-tag` finds a key written with a separate accent or spaces at its ends**, and says why a tag starting with
  `aws:` stays (it said there was no such tag). Settings that name an `aws:` key now say why too.
- **A bucket with 50 tags gives the same plain answer everywhere**: grants, size limits, network rules, scanning, object lock and access
  points now say how many tags to remove and with which command. When `extra_tags` alone is too much, the refusal names that setting.
- **A bucket policy written in another spelling is no longer reported as changed.** One action or a list of one, `"*"` or `{"AWS": "*"}`,
  an account number or its root ARN, capitals in an action, `false` without quotes: AWS reads them the same, and now the check,
  plans and `tw-s3 who` do too.
- **Policies with exceptions say what they really give.** `NotAction` with one setting read as "everything except settings", though every
  other setting was given; it now names that action. A file name start such as `raw*` reads "names starting with raw" and no longer looks
  like one file, a wildcard that takes in your bucket reads as the bucket and all its objects, and a `NotPrincipal` or `NotResource` that
  leaves everything out says nobody or nothing.
- **Adopting a bucket names statements it replaces** also when they carry a name this tool uses but say something else.
- **Names in any script, with emoji or odd spaces, read right everywhere.** A lifecycle rule, notification, replication rule or archive
  tier made by hand on a folder whose name holds a line break or a terminal code could break up a plan or a page; such characters
  are now shown as escapes, and a name with a space at an end is in quotes. Policy conditions keep their letters.
- **Tags say which character is not taken**: `not 😀`, or `not U+3000 (ideographic space)` for one that looks like another. An accent typed as
  a character of its own (as on a Mac) is taken as the letter it makes, a wide or no-break space in a description as a plain space, and
  rare letters count as two towards the 128 and 256 characters, as S3 counts them, so S3 no longer refuses them at the apply.
- **A folder this tool does not take says why**: for grants, notifications, scans, access points, replication and archive tiers the refusal
  names the letter or space, where it spoke only of wildcards or a slash.
- **`tw-s3 serve` uses less memory after many changes.** Each change read all the kept undo files (up to 200) into memory at once,
  only to number its own, and the service stayed that large. After a thousand changes to the sample it now takes about 42 MB, where it
  took 78 MB.
- **Plans and undo files from an earlier version work after an upgrade, or say why not.** A CORS or backup-off plan made before the
  upgrade was refused as if somebody had changed the bucket, only because the plan's own words had changed; it is now applied. A
  new bucket from a 0.1 plan was made well but reported as not as planned. An older undo file of a removed access point blamed your
  naming rule and can now be used. Where an old plan cannot be used, the message says an earlier version may have made it and
  to make the plan again, not that the bucket changed. A plan or undo file for something tw-s3 no longer does says so, with the
  way on.
- **A network that drops in the middle of a change leaves a clear state, and going back or on just works.** `tw-s3 undo` that was cut
  off part-way can be run again and finishes; before, it refused and told you to undo the later apply first, which would have put the
  change back. A grant on an access point that stopped after its record can be finished by asking for it again; before, the tool said the
  person had access already while the point did not let them in. Messages no longer speak of "calls before it" when the first call
  failed: they say nothing was changed. When every call was made and only the look afterwards failed, the message says that nothing is
  left to do. A secure connection that breaks, or an answer cut short, now counts as "may or may not have been made". When the one call
  in doubt turns out not to have been made, `tw-s3 undo` says so. Planning a one-time copy again warns when an earlier one may be
  running already, as a second one is charged again.
- **A full or read-only disk no longer leaves half a file, and the message says what is wrong.** `tw-s3` says that the state folder
  cannot be written, why (the disk is full, the disk is read-only, permission denied) and what to do. A plan file that was there
  stays as it was, and no half or empty plan, undo file or reading is left. An apply keeps room for its undo file before it changes
  anything, and changes nothing when there is none. `tw-s3 check --save` still shows what it found, with exit code 1 and `not_kept`
  in `--json`. The console's pages still open and say that nothing is kept; a change that was made is told as made; and storage
  numbers that could not be kept are not read, as each reading costs money. `tw-s3 doctor` finds a full disk too.
- **A computer clock that jumps, or is hours off, no longer confuses plans, undo files and the nightly check.** A saved plan is
  still made only once when the clock was set back after saving it, and undo files keep the order the changes were made in, so
  clearing old ones never takes the newest. A check, storage numbers or a hidden Needs you item dated ahead of the clock no longer
  count as fresh until the clock gets there: the check's line and `tw-s3 doctor` say that the clock was changed, the numbers are
  read again and the item comes back. When AWS refuses a request because of the time, the message says how far this computer's
  clock is off ("about 3 hours behind AWS's") and to set it right, not to sign in again. The time shown for the next nightly check
  is also right on the night summer time starts or ends.
- **Every refusal says what to do next.** About seventy more AWS answers have plain words with a step, such as a limit reached, a policy
  that names somebody who is gone, a KMS key that is off or a clock that is wrong. An answer tw-s3 has no words for says
  where to find AWS's own reason (CloudTrail's Event history); before, it showed only a code. File commands now speak of your
  own sign-in when S3 refuses one, not of the tool's role. New `--json` keys with the reason in words: `why` in the `errors` and
  `refused` rows of `check` and `reads`, `reasons` in `tables list`, `multi_region_why` in `access-point NAME list`.
- A plan file whose parts do not belong together is refused before AWS is asked, even when its checksum was worked out again:
  calls for another bucket or account than the plan names, calls its kind of plan never makes, the same call twice, or one that
  turns versioning or a public access block off. Before, such a change, repair or delete plan had its own bucket checked and
  then changed, or deleted, the other one. A field added to a call by hand is now found too.
- Two `tw-s3` commands, or a command and `tw-s3 serve`, can run at the same moment without spoiling each other's files. A plan
  started twice is made once, and the second start is refused. A plan file is replaced in one step, so `tw-s3 apply` never reads
  half of one that is being saved again. The undo file of a change still being made is never cleared away, and `tw-s3 undo`
  refuses it until the change has ended, however long that takes.
- Bucket names, folders, tags, ARNs, account numbers, regions and network IDs that could never be right are refused before AWS
  is asked anything, on every command and every console form. Before, most were refused only after the tool had looked up your
  sign-in, so a typing mistake could show a sign-in error instead, and the file commands sent a mistyped bucket name to S3. An
  IP address or a name with two dots in a row is no longer taken as a bucket name, folders too long for S3 are refused, and
  `tw-s3 setup` and `tw-s3 uninstall` refuse an `--account-id` that is not 12 digits (uninstall put it in the commands it prints).
- A file version whose retention has run out reads "retention ended", and `rm` and `restore` no longer say that it keeps
  its protection.
- Plans and the Storage card say when a folder's files expire between two storage moves, before the first class's minimum days
  are over (S3 bills them anyway); before, nothing was said. A folder list with one folder inside another now names
  the inner one whichever comes first.
- Buckets that never held anything show 0 B and $0 on the Overview, the Buckets and Regions lists and their own page, instead of
  "once S3 reports sizes", which never came. The tool takes them as empty when S3's free daily report (Storage Lens) lists
  them with nothing in them. While no size is known at all, the header says so instead of "Sizes as of". A zero now reads
  0 B and $0 everywhere sizes and costs are shown (it was 0 GB and $0.00).
- The S3 check warns in amber when CloudTrail history is incomplete, on the Overview, Buckets and Regions. The bucket list explains changes since
  the daily check, and a delayed tag lookup can no longer overwrite a newer check.

- Event notifications for a folder: S3 gives the folder filter back in another spelling than it was sent, so any folder was
  refused as overlapping one that has a notification, and a notification just set was reported as not as planned.
- Bucket pages show Inventory schedules, formats, versions and folders alongside the account's Storage Lens export.
  Missing settings are identified, and Hidden cost and the clean-up plan warn when totals cover only part of a report.

- Hiding account numbers in errors no longer cuts 12 digits out of a plan's checksum.
- Lifecycle rules made by hand are read in full: tags, sizes and a folder combined with them are no longer left out, so a
  change to one shows as a difference. A rule that moves files on a date no longer stops a plan for the bucket.
- A move of every file to Glacier or Standard-IA always asks for the bucket name. It did not when a rule that was switched
  off, or only for some tags or sizes, had the same move.
- A bucket with a tag that has no value can be adopted, changed and checked where the storage leaves the empty value out of
  its answer; the tool stopped with an unexpected error.
- Adopting or emptying a bucket that would end with more than 50 tags is refused before anything changes, and the
  message says how many tags to remove. Before, S3 would have refused the last step, with the other settings already changed.
- Adopting a bucket keeps the Description someone gave it, and the plan names every other tag it overwrites or removes.
- Tags of your own that start with "Tw", such as `Twitter`, show in the Buckets list and on the Change form. New tags that start with
  `Tw` and a capital letter are refused: the tool keeps its own records under such names.
- The Change form leaves a tag it did not change exactly as it was, also one with spaces at its ends or a sign this tool
  would not write itself.
- An emoji saved in Settings > S3, in an owner's name for example, made the tool unable to start. Such a file is read again,
  and a copy is kept when it is next saved.
- Saving in Settings > S3 keeps settings in `console-settings.toml` that this version does not know, such as a newer
  version's after going back. It used to drop them.
- `tw-s3 who`, the Access card and the Exposure score now call a policy statement open to anyone when its condition does not
  limit who gets in, such as "only over HTTPS" or "from any address". Before, any condition was enough to pass. The card's
  status then says "Open to anyone". Some scores may go down.
- A statement someone else wrote under one of the tool's own names is listed like any other; it used to be left out.
- The "TLS only" check passes only when the whole bucket refuses plain HTTP, not one folder or some callers.
- Unusual policies (a single statement, missing or odd parts) no longer stop `tw-s3 who`, `check` or `adopt`. Long lists of
  names are shortened on screen; `--json` has them all.
- CLI and service errors hide AWS credentials, account numbers and signed links. HTTP logs omit request
  details. Unexpected CLI errors report their type without printing a traceback. A longer number, such as the date and
  time in a file path, is left as it is.
- A bucket's encryption reads as what it is: with none set, the bucket page says so (it said "Not known"); AWS's own KMS
  key for S3 is told apart from a key of yours, with what that means for other accounts; and How to access no longer
  says a bucket on dual-layer KMS without a named key uses no KMS key.
- `tw-s3 rm` no longer removes a file for good in a bucket where versioning is off or paused: it stops and says so. It used
  to delete the file there and still say that every version was kept. After `put` and `restore` the tool now also says when
  the bucket keeps no older versions.
- `tw-s3 files --versions` shows a file whose versions run over to the next page as it is now; the next page showed an old
  version's size, and a deleted file as if it were still there. It also counts delete markers apart from versions.
- `get`, `link` and `restore` with the ID of a delete marker or an unknown version say so, and how to find the right one.
- Share links (`tw-s3 link`) go straight to the bucket's own region. For a bucket in a region
  that AWS keeps off until you turn it on, such as Bahrain or Cape Town, the link did not work.
- A file command that S3 turns down without a reason says what to check: the sign-in, then the bucket's region.
- Overview and Buckets explain when a check could not read buckets. Files distinguishes an empty bucket or folder
  from a search with no matches or a page with no entries.

- A plan that writes a bucket's tags now says, under Details, that tags AWS itself keeps on the bucket (names starting
  `aws:`, such as GuardDuty's on a scanned bucket) are sent back with them. The real run always did this; the dry run
  did not say so.
- `tw-s3 replicate --existing --apply --json` follows its schema file: the copy job's `job_id` is now written down there.
- `tw-s3 files` and the Files card say when a page stopped at its limit and that there is more, and a search says it
  looked at one page only. The Python example on the How to access card lists every file; it stopped after 1,000.
- Files whose names start with a slash or have two slashes together can be reached in `tw-s3 files` and on the Files page:
  the folder `/` opened the top of the bucket again, and going up from `a//` skipped a folder.
- `tw-s3 rm` takes a name with spaces at its start or end when you type it back, and no longer shows a name in lower case
  when it says which `--confirm` to add.
- The file commands the tool suggests (restore, look again, the Files page's copy boxes) put quotes around names that need
  them, and looking again for one file now finds it.
- A file name S3 cannot hold (over 1,024 bytes, or not valid text) is refused in plain words before anything is sent, and
  `--search` finds an accented letter however it was stored.
- Files and access point pages reject malformed names before showing commands or looking up an access point.

- S3 pages now say “not known yet” for missing object counts and storage prices. Tiny buckets keep their size,
  and the cost trend stops at zero when storage use falls.

- A settings file or `TW_S3_` variable with a number thousands of digits long, lists nested too deeply, or a path this
  machine cannot have gets one plain line naming the setting; it ended in a crash. A wrongly typed variable is now named
  too, and very long values are cut in the error.
- `tw-s3 undo` works straight after the service was stopped in the middle of an apply (it made you wait 15 minutes), and
  the undo file no longer says the step under way at that moment was never made.
- `tw-s3 delete --confirm NAME --json` gives `plan_file` (null) like every other command that plans; it was left out.
- A plan file is refused when anything was added to it by hand, not only when something in it was changed.
- `tw-s3 install` makes the console's token file readable by you only. Before, it called a file others could read ready,
  and the console then refused it.
- A change that stops half-way can be finished by planning it again, or undone. The tool lists what was made and what was
  not, and a change that stopped early can no longer be repaired back to weaker encryption.
- When AWS gives no clear answer, the tool says the change may or may not have been made, and does not send it twice. It
  could say "Nothing was changed" when something was.
- A sign-in that runs out is picked up again once renewed, without a restart, and says so in plain words. Throttling,
  missing permissions, network trouble and regions that are not turned on are explained too.
- Two changes at once, or a page opened during one, no longer lose each other's records.
- Several pages or people at once on the service: settings saved in two tabs at the same moment both count without a
  restart, a page or plan never mixes the old and the new settings, and a plan sent twice by a double click is made once.
- The nightly check stops when the sign-in runs out and keeps the last full result, instead of listing every bucket as
  unreadable.
- The check notices a bucket key that was turned off, and changes by hand to lifecycle rules and kept versions. It no
  longer reports a difference when AWS only returns the same policy in another order.
- Tags that AWS adds itself are kept on every tag change. Before, S3 refused the change.
- A bucket that cannot be read stays on the list, with the reason.
- Storage sizes include the extra size S3 bills for small and archived files, and an emptied bucket no longer keeps its
  last size.
- Storage numbers are read every hour until the day's figures are in, whether or not a page is open.
- When AWS stops answering, a check of many buckets ends within minutes and says which could not be read. It waited for
  every bucket in turn, which could take hours in a large account.
- The service answers odd or oversized requests with a plain error instead of a crash or no answer, and AWS calls give up
  after a short wait instead of minutes.
- Plans say what they do in plain words, one line for each step, with the exact AWS calls under Details. "Nothing to do" is
  said when a setting is already as asked.
- Pages explain each AWS term where it is used, times say their zone, and the pages work with a keyboard and a screen
  reader.
- The check, the Overview and the Buckets list stay quick with thousands of buckets, and accounts allowed more than
  10,000 buckets work.

## 0.6.0 (2026-12-15)

- **Release image** for the free console's Install button (install contract v1): `tw-s3-image`
  answers `setup plan`, `setup apply` and `serve`. Setup makes the narrow role and a runner (an IAM
  user that may only switch to that role, with one access key kept owner-only in the tool's data
  folder); the admin's short-lived credentials arrive on standard input and are never written down.
  The image, its checksum and the console's install details are attached to the GitHub release.
- New since 0.5.0: access grants (`grant`, `revoke`), storage class
  transitions, event notifications (`notify`), the All accounts inventory (`org_accounts`),
  account defaults (`setup --block-public-access`, `kms_everywhere`, `account_regional_names`) and
  backups (`backup`, `setup --backups`).
- The old names from before 0.5.0 still work in this release (0.5.0 was never released).
- New setting `runner_user_name` (default `tidewater-s3-runner`).

## 0.5.0 (2026-12-15)

- New names: the package is `tidewater-s3` (import `tidewater_s3`), the command is `tw-s3`, and the
  environment variables are `TW_S3_SETTINGS` and `TW_S3_*`. New plan files say `tidewater-s3/plan`.
- The old names work for one release and go in the next: the `buckets` command (prints a note, then
  runs `tw-s3`), `import tidewater_buckets` (the same modules), `BUCKETS_SETTINGS` and `BUCKETS_*`
  (a `TW_S3_` one wins), and plan files made by 0.4 (kind `tidewater-buckets/plan`, seal kept).
- Unchanged, so what exists keeps working: the `ManagedBy` tag value, the role and policy names,
  the KMS alias, the token and state folders and the console id (all still settings).
- Depends on the shared kit by its new name, `tidewater-toolkit` (import `tidewater_toolkit`).

## 0.4.0 (2026-12-15)

- `buckets setup`: the narrow role (make and configure buckets, delete an empty one; never objects or
  ACLs), and optionally a KMS key (`--kms`) and an access-log bucket (`--log-buckets`) per region.
  Reads what is there and plans only what is missing; dry run unless `--apply`; prints the settings
  lines to add.
- `buckets install`: plugs the tool into the free console (`console ensure`): token file, the
  console started if none answers, the tool's plug-in file; `--dir` writes a systemd unit that keeps
  `buckets serve` running.
- Setting `role_arn`: sign in as yourself, then switch to the narrow role for every command.
- A short demo (`examples/demo.sh`, output in `DEMO.md`) and the Apache 2.0 licence.

## 0.3.0 (2026-12-15)

- `buckets serve`: the `/v1/` service a console plugs into (manifest, status, needs, agents, pages
  and forms as data, plan and apply of sealed plans), its OpenAPI file; `check --save`; `schedule`.

## 0.2.0 (2026-12-15)

- Any commercial region with a KMS key per region, folders, `change` (loosening refused), `adopt`,
  `check --fix-plan`, `delete` of empty managed buckets with the name typed back. Built on the shared kit.

## 0.1.0 (2026-12-15)

- `new`, `apply` (only the sealed plan), `check`, `settings`; `--json` on every command.