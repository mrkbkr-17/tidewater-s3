# Tidewater for Amazon S3

## Make safe buckets, and know who can open them

Make a private, encrypted bucket from one short form. See what each bucket costs, who can open it, and what changed.

![The overview of Amazon S3 in Tidewater: what needs action, total size, cost this month, and the largest buckets](docs/images/readme/overview.png)

*The overview, with made-up data.*

**[Install it](#install)**: you paste one block, then your browser leads you through the rest. It's free to use, with the source
code open to read and change, and it runs on your own computer.

## Everything you can do with it

The label shows the level it needs. You choose the level when you connect S3 to AWS.

### All your buckets in one place

- **See every bucket.** You see every bucket in your AWS account. If you choose Manage, you see size and settings only for the buckets Tidewater manages. `View`
- **Make a bucket with one form.** Private and encrypted from the start. You see what will be made before it's made. `Manage`
- **Names that make sense.** Suggested from your project and environment. `Manage`
- **Take over buckets you have.** Only their tags, or their settings too. You see the changes first, unless you let it take over new buckets by itself. `Manage`
- **High-speed buckets.** For work that needs the fastest storage. `Manage`
- **Table buckets.** For tables you want to query, with namespaces. `Manage`

### Stay safe

- **See who can open each bucket.** People, groups, roles and other AWS accounts. `View`
- **A check every night.** It tells you when a bucket no longer matches your rules. `Manage`
- **Repair in a few clicks.** See what would change, then put the bucket right. `Manage`
- **See what changed.** The history of changes, also the ones made outside Tidewater. `View`
- **Lock files.** So they can't be deleted or changed for the time you choose. `Manage`
- **Allow only your network.** Only your private networks in AWS (VPCs) can open the bucket. `Manage`

### Save money

- **See what each bucket costs.** Its size and its price, and where the month is heading. `View`
- **Move files to cheaper storage.** By themselves, after the number of days you choose. `Manage`
- **Clean up by itself.** Old files go after the number of days you choose. Earlier versions go after 7 days. Off unless you ask for it. `Manage`
- **Get a warning.** When a bucket grows past the size you set. `Manage`

### Share with the right people

- **Give access in plain words.** Read, Write, Read/write or Admin, for a role or a user. For people and groups too, once you turn on their list in Settings. `Manage`
- **Share one folder.** The rest of the bucket stays closed to them. `Manage`
- **Take access away.** From the same list. `Manage`

### Connect your apps

- **Tell an app about new files.** AWS sends a message when a file arrives. `Manage`
- **Access points.** A separate door for each app, with its own rules. `Manage`
- **Open files from a website.** Choose which web addresses may do it (CORS). `Manage`

### You decide what it may do

- **View**: it only looks. It can't change anything.
- **Manage**: it also creates buckets and manages their settings.

You can change the level later. It changes only the buckets it made, and any you ask it to take over. It never opens, copies, changes or
deletes your files itself.

**More:** [How it works](#how-it-works) · [First steps on the command line](#first-steps-after-installing) · [Every feature at a glance](#every-feature-at-a-glance) · [Upgrading](#upgrading) · [Uninstall](#installed-with-apt) · Security (SECURITY.md)

## Install

You paste one block into a terminal, then do the rest in your browser.

**What you need**

- A server or a computer that is always on, with Ubuntu 26.04 or Debian 13, and a user on it that may use `sudo`. It
  needs an Intel or AMD processor.
- An AWS account, a little later in the setup, and a sign-in there that is an administrator. The setup helps you make an
  account if you have none.

### 1. Install the console

**Why:** the console is the website where you use Tidewater for Amazon S3. It runs on your own computer.

**What to do:** copy the whole block, paste it into a terminal on that computer, and press Enter. It doesn't matter which
folder you are in.

```bash
sudo apt update &&
sudo apt install -y curl &&
sudo curl -fsSLo /usr/share/keyrings/tidewater-archive-keyring.gpg \
  https://apt.tidewater.tools/tidewater-archive-keyring.gpg &&
sudo curl -fsSLo /etc/apt/sources.list.d/tidewater.sources \
  https://apt.tidewater.tools/tidewater-stable.sources &&
sudo apt update &&
sudo apt install -y tidewater-console
```

What each line does:

1. Refreshes the list of software.
2. Installs curl, a download tool.
3. Saves Tidewater's signing key, so your computer can check the download is genuine.
4. Tells your computer where Tidewater's software is.
5. Refreshes the list again.
6. Installs the Tidewater console. The setup adds Amazon S3 when you choose it.

**What you should see:** "TIDEWATER IS INSTALLED" and a link. Ubuntu may print a few lines after it, so scroll up a little.
Nothing has happened in AWS.

### 2. Open the link

**Why:** the link has a setup code in it. The code proves that you are the person who installed Tidewater.

**What to do:**

1. Open the link on any computer on the same network.
2. Your browser shows a warning the first time. That is expected: Tidewater made its own certificate, and your browser hasn't
   seen it before. The connection is still encrypted.
   - Chrome: choose "Advanced", then "Proceed to 192.0.2.10 (unsafe)".
   - Edge: choose "Advanced", then "Continue to 192.0.2.10 (unsafe)".
   - Firefox: choose "Advanced", then "Accept the Risk and Continue".
   - Safari: choose "Show Details", then "visit this website", then "Visit Website".

   Your own address is in place of 192.0.2.10.

**What you should see:** the page "Create the admin account".

**The link doesn't work?** Open the address printed under it, and type the setup code that is printed there too. The code works for
60 minutes. For a new one, run `sudo tidewater-console setup-code`.

### 3. Set up the console

**Why:** Tidewater has to know who runs it and which AWS account it should work in. You answer this once, for all tools.

**What to do:** follow the pages. Your place is saved, and **Back** always works.

1. **Create the admin account.** Choose a name and a password of at least 14 characters.
2. **Choose how to sign in from now on.** "With AWS" is best for a team. "With the admin account only" is fine if only you use
   Tidewater. You can change this later in Settings.
3. **Choose the AWS account.** Press **Open AWS**, sign in, copy the account number from the top right of AWS's page, and paste it in
   Tidewater. You need to be an administrator of that account.
4. **Choose a region.** A region is one of AWS's locations. Your new buckets go there. If you're not sure, keep the one shown.
5. **Set up AWS sign-in**, if you chose it. The pages lead you through it, or press **Do this later**.

**What you should see:** the page "What do you want to set up?". Nothing has been made in AWS for S3 yet.

### 4. Turn on Amazon S3

**Why:** you decide what Tidewater may do with your buckets, and you give that permission yourself on AWS's own page. Tidewater never gets
your AWS password.

**What to do:**

1. Tick **Amazon S3** and choose a level:

   | Level | What it may do | What AWS charges |
   |---|---|---|
   | **View** | Sees your buckets and what they cost. It can't change anything | About 1 cent a month for each bucket |
   | **Manage** (suggested) | Everything in View, and it creates buckets and manages their settings | About $1 a month, plus AWS's normal price for the files you store |

   Tidewater itself is free.
2. Press **Next: check your choices**. If everything is right, press **Confirm and set up**. Tidewater installs S3 on this computer
   while you go on.
3. Do the steps on AWS. The page lists them, and AWS opens in a window beside it. You build a stack named `tidewater-s3`. A
   stack is AWS's name for a set of things made from one file.
   1. Press **Open CloudFormation in AWS**. Check the account number and the region at the top right of AWS's page.
   2. In Tidewater, press **Download the setup file**. On AWS, choose **Upload a template file**, then **Choose file**, and pick
      `tidewater-s3-setup.yaml`. Choose the **Next** button.
   3. Check that the stack name is `tidewater-s3`. Choose the **Next** button.
   4. At the bottom of the page, tick the box that starts "I acknowledge". Choose the **Next** button.
   5. Choose the **Submit** button. Nothing is made in AWS until you do.
   6. Wait about 2 minutes, until AWS says **CREATE_COMPLETE**. Open the tab **Outputs** and open the link in the row
      **FinishInTidewater**.

**What you should see:** the Tidewater window goes on by itself. It says that Amazon S3 is on and how many buckets it found.

**Something looks different?** The Connect AWS guide (docs/connect-aws.md) explains every step and the errors AWS can show.

### Add Amazon S3 to a console you already have

**What to do:** on Home, or in the menu, press **Add a tool**, then **Add** beside Amazon S3. Go on from
[Turn on Amazon S3](#4-turn-on-amazon-s3). Tidewater doesn't ask for the account, the region or your sign-in again.

If Tidewater can't install tools on your computer by itself, run this command, then press **Check again**:

```bash
sudo apt install -y tidewater-s3
```

If apt stops and names `tidewater-console-tools`, your console is too old for this version of S3. Nothing was installed. [Update
the console](#upgrade-with-apt) and try again.

### What gets made in AWS, and what it costs

AWS makes these in the stack `tidewater-s3`:

| What | Its name in AWS | Cost |
|---|---|---|
| A role that only Tidewater uses | `tidewater-buckets` | Free |
| A way for this computer to sign in by itself | `tidewater-buckets-connect` and `tidewater-buckets-machine-…` | Free |
| A key that encrypts your buckets, only with **Manage** | `alias/tidewater-buckets` | About $1 a month |

**What Tidewater never does:** open, copy, change or delete your files itself, change the rest of your account, or see your AWS
password.

**What you should know about Manage:** AWS lets Tidewater change the settings of every bucket in the account. Tidewater itself only
changes the buckets it made, and any you ask it to take over. Some settings affect files. Clean-up rules remove old files, and access
rules decide who can open them.

**What it can read about people, at both levels:** if your account uses IAM Identity Center, the names, email addresses and other contact details
of the people in it. The role has this permission from the start, also while the owner list is off.

### After setup

S3 checks your buckets by itself, and again every night at 02:30. A check only reads. If you let Tidewater manage new buckets by
itself, it also adds their tags. To change the time, open **Settings > S3 > Nightly check**.

With **Manage**, press **New bucket** when you are ready to make your first one. Its files are kept until you delete them, unless you
choose otherwise.

You don't need to run `tw-s3 setup` after this: the pages made what it makes.

To go from View to Manage, or back, press **Change what it may do** in **Settings > Amazon S3**. The Connect AWS guide (docs/connect-aws.md), "Change what
Tidewater may do", has the steps.

**Lost your password or your phone?** Run `sudo tidewater-console setup-code` and type the new code.

### Disconnect S3 from AWS

**Why:** removing the program from your computer removes nothing in AWS. Do this first if you want S3 out of your account.

**What to do:**

1. Turn off what you don't want on your buckets any more. What you set on a bucket stays on it: access you gave, notifications, and
   request numbers, which cost about $4.80 a month for each bucket.
2. In the console, open **Settings**, then **AWS connection**. In the row of Amazon S3, press **Disconnect**, then **Disconnect S3**.
3. Press **Open the stack in AWS**. Choose the stack `tidewater-s3`, then **Delete**, and confirm it.
4. Go back to Tidewater and press **I’ve deleted the stack**.

**What you should see:** Amazon S3 is no longer connected.

**What stays:** your buckets and files are never deleted by this. If you had **Manage**, the key stays too, so files locked with it can
still be read. It costs about $1 a month until you delete it yourself in AWS.

**Only for a while?** Press **Turn off for now** on S3's settings page. S3 sends nothing to AWS, and **Connect again** goes on with
the same stack.

### Memory

The service may use 1.5 GB of memory. At that limit it is stopped and starts again by itself, so it cannot take the computer
down. That is enough for about 2,000 buckets, and a small server with 2 GB can hold it. **With more than 2,000 buckets, use a
computer with 4 GB or more and set 3 GB:**

```
sudo systemctl edit tidewater-s3
```

Write these lines and save. Keep the two numbers this close together, or a service at its limit can stand still instead of
starting again:

```
[Service]
MemoryHigh=3048M
MemoryMax=3G
```

Then start the service again:

```
sudo systemctl restart tidewater-s3
```

Updates keep your numbers. When the limit stopped the service, `systemctl status tidewater-s3` says so.

| Buckets | Most memory used, in MB |
|---|---|
| 200 | 376 |
| 1,000 | 514 |
| 2,000 | 1,081 |
| 5,000 | 1,960 |

Measured with made-up buckets, more than a year of daily numbers for each, and ten people opening pages at once. Reading from
AWS adds about 60 MB.

## How it works

Safe S3 buckets, made the same way every time. Every change starts as an exact preview of the AWS
calls; then the tool makes the bucket, reads it back and proves it matches, and a nightly check
tells you if anyone has loosened it since. It keeps no database: the bucket's own tags are the
record. Free to use, with the source code open to read and change.

- **One command or one page**: the `tw-s3` command line (`--json` on everything), and a small
  `/v1/` service that the free Tidewater console draws its pages from.
- **Nothing hidden**: a plan is the exact list of calls with their parameters, sealed with a
  checksum; `apply` makes only that plan, and refuses one changed by hand or one whose bucket has
  changed since. Every apply first writes an undo note (`undo/` in the state folder): the plan, the
  bucket's settings before, each call as made, failed or never made, and the steps that go back.
  `tw-s3 undo` plans that way back from the file.
- **Guardrails no setting can loosen**: public access blocked, ACLs off, encryption on (a KMS key
  in the bucket's region where the sensitivity needs one, refused rather than weakened), versioning
  on, TLS 1.2 or newer only. Everything else (names, regions, retention, tags, folder layouts) is a
  setting with a sensible default.
- **Least privilege**: `tw-s3 setup` makes a narrow role that may make and configure buckets and
  delete an empty one, and is denied reading, writing or deleting objects. Installed with apt and set up in your browser?
  Then you don't run it: the pages make that role.

Status: version 0.8.0, tested offline and once in a live account (two regions: create, check,
change, repair). Built on the shared kit (`tidewater-toolkit`).

## New names in 0.5.0

This tool was called Tidewater Buckets. Since 0.5.0 the package is `tidewater-s3` (import
`tidewater_s3`), the command is `tw-s3`, and the environment variables start with `TW_S3_`. Plan files
made by 0.4 still work. Names inside AWS and on disk (the role, the KMS alias, the token and state folders, the console id
`buckets`) are unchanged. The `ManagedBy` tag value is `tidewater-s3` for new things; buckets marked
`tidewater-buckets` still count and keep that mark.

## Try it with no AWS account

Serve made-up data and look at it in a console: `tw-s3 serve --sample` (see [Sample mode](#sample-mode)).

## Every feature at a glance

Where each feature lives: the `tw-s3` command (every one also takes `--json`) and the place in the
console's **Amazon S3** section (tabs **Overview**, **Buckets**, **All accounts**, **Regions**, **Tables**;
a bucket's page from the Buckets list; the **New bucket** request; **Settings > S3**). "None" means
there is no command or console place for it.

| Feature | Command | Console | More |
|---|---|---|---|
| New bucket: preview, then make exactly the plan | `tw-s3 new`, `tw-s3 apply` | New bucket request (Advanced settings, Bucket kind: Standard or High-speed) | [Commands](#commands) |
| Change a bucket (retention, sensitivity up, folders, tags, owner) | `tw-s3 change` | Bucket page: Change settings | [Commands](#commands) |
| Bring in a bucket made elsewhere | `tw-s3 adopt` | None | [Commands](#commands) |
| Stop managing a bucket (only Tidewater's own tags go) | `tw-s3 stop-managing` | Bucket page: Stop managing | [Commands](#commands) |
| Delete an empty bucket (name typed back) | `tw-s3 delete` | Bucket page: Delete (empty buckets only) | [Commands](#commands) |
| Take one apply back, from its undo file | `tw-s3 undo` | None | [Undo an apply](#undo-an-apply) |
| Nightly check and repair plans | `tw-s3 check`, `check --fix-plan`, `check --save`, `tw-s3 schedule` | Overview header pill, Buckets status, bucket page: See the repair plan | [The service](#the-service-tw-s3-serve) |
| Regions: KMS key, log bucket, what each can make | `tw-s3 regions` | Regions tab | [Commands](#commands) |
| What the tool needs in the account | `tw-s3 setup` | None (or the console's Install, below) | [Set up an account](#set-up-an-account-once) |
| Plug into the console, and the service it reads | `tw-s3 install`, `tw-s3 serve`, `tw-s3 openapi` | The whole Amazon S3 section | [Plug into the free console](#plug-into-the-free-console) |
| What is still missing on this machine, with the next step for each (changes nothing) | `tw-s3 doctor` | None | [What the doctor tells you](#what-the-doctor-tells-you) |
| What setup and install made, and how to remove each (a list; removes nothing) | `tw-s3 uninstall` | None | [Uninstall](#uninstall) |
| Made-up data, no AWS | `tw-s3 serve --sample` | Every tab, labelled as sample | [Sample mode](#sample-mode) |
| Settings | `tw-s3 settings` | Settings > S3 | [Settings in the console](#settings-in-the-console-settings--s3) |
| Bucket names | `tw-s3 new --name`, `--code` | New bucket request | [Bucket names](#bucket-names) |
| Owner picker and owner list from Identity Center | `tw-s3 owners` | New bucket request and Change settings: Owner; Settings > S3 | [Bucket owner picker](#bucket-owner-picker) |
| Tags of your own | `tw-s3 change --tag`, `--remove-tag` | Bucket page: Change settings | [Tags of your own](#tags-of-your-own) |
| How to access a bucket | `tw-s3 access` | Bucket page: How to access, Open in AWS console | [How to access a bucket](#how-to-access-a-bucket) |
| Versioning and object lock on new buckets | `tw-s3 new --object-lock` | New bucket request | [Object lock](#object-lock) |
| Access grants (role, user, other account, group) | `tw-s3 grant`, `tw-s3 revoke` | Bucket page: Access card, Add access | [Access grants](#access-grants) |
| Storage class transitions | `tw-s3 storage` | Bucket page: Storage card, Change storage | [Storage class transitions](#storage-class-transitions) |
| Event notifications | `tw-s3 notify` | Bucket page: Set event notifications | [Event notifications](#event-notifications) |
| CORS for web apps | `tw-s3 cors` | Bucket page: Set browser access (CORS) | [CORS for web apps](#cors-for-web-apps) |
| Replication | `tw-s3 replicate`, `copy-jobs` | Bucket page: Set replication | [Replication](#replication) |
| Object lock on an existing bucket | `tw-s3 lock` | Bucket page: Turn on object lock | [Object lock on an existing bucket](#object-lock-on-an-existing-bucket) |
| Archive tiers and inventory reports | `tw-s3 tiering`, `tw-s3 inventory` | Bucket page: Set archive tiers, Set inventory reports | [Archive tiers and inventory reports](#archive-tiers-and-inventory-reports) |
| Empty a bucket (S3 removes everything) | `tw-s3 empty` | Bucket page: Empty, Stop emptying | [Emptying a bucket](#emptying-a-bucket) |
| Size alerts | `tw-s3 limit`, `tw-s3 sizes` | Bucket page: Set a size limit; Overview and Needs you | [Size alerts](#size-alerts) |
| All accounts (settings list) | None (setting `org_accounts`) | All accounts tab | [All accounts](#all-accounts) |
| Account defaults (account public access block, KMS everywhere) | `tw-s3 setup --block-public-access`, `--kms` | None | [Account defaults](#account-defaults) |
| Backups (AWS Backup) | `tw-s3 backup` | Bucket page: Set backups | [Backups](#backups) |
| Cost tags and savings tips | `tw-s3 setup --cost-tags`, `tw-s3 tips` | Overview: Possible saving | [Cost tags and savings tips](#cost-tags-and-savings-tips) |
| Who can reach it | `tw-s3 who` | Bucket page: Access card | [Who can reach it](#who-can-reach-it) |
| Overview: total size, cost, hidden cost, top buckets, requests, activity | None | Overview tab | [The Overview](#the-overview) |
| Request metrics (paid, per bucket) | None | Overview: Requests and errors; bucket page: Turn on request metrics | [The service](#the-service-tw-s3-serve) |
| Changes made outside Tidewater (CloudTrail) | `tw-s3 check --save` | Overview: Recent activity, in amber | [The service](#the-service-tw-s3-serve) |
| Forgotten buckets | `tw-s3 reads` | Overview: No longer matches your rules | [Forgotten buckets](#forgotten-buckets) |
| Exposure score | `tw-s3 exposure` | Overview: Shared outside this account | [Exposure](#exposure) |
| History by month | `tw-s3 history` | Overview: History card | [History by month](#history-by-month) |
| Files and share links (your own sign-in) | `tw-s3 files`, `get`, `put`, `uploads`, `versions`, `old-versions`, `link`, `rm`, `restore`, `class` | Bucket page: Files (shows the commands) | [Files and share links](#files-and-share-links-your-own-sign-in) |
| Install with apt on Ubuntu 26.04 and Debian 13 (the first release installs on these only) | None (`sudo apt install tidewater-s3`, see Install) | None (the package brings the console with it) | [Install](#install), [Upgrading](#upgrading) |
| Export as OpenTofu, Terraform or CloudFormation | `tw-s3 export` | Bucket page: Export | [Export](#export-a-managed-bucket-as-infrastructure-code) |
| LocalStack | None (setting `endpoint_url`) | None | [LocalStack](#localstack) |
| S3 Access Points | `tw-s3 access-point`, `grant --access-point` | Bucket page: Access points | [S3 Access Points](#s3-access-points) |
| Network-only access | `tw-s3 network` | Bucket page: Set network-only access | [Network-only access](#network-only-access) |
| All accounts from AWS Organizations | `tw-s3 accounts`, `tw-s3 setup --org-role` | All accounts tab | [All accounts from AWS Organizations](#all-accounts-from-aws-organizations) |
| Directory buckets (S3 Express One Zone) | `tw-s3 new --kind express` | New bucket request (Advanced settings, Bucket kind: High-speed bucket); Buckets: Kind filter | [S3 Express One Zone](#s3-express-one-zone-directory-buckets) |
| Table buckets (S3 Tables) | `tw-s3 tables` | Tables tab | [Table buckets (S3 Tables)](#table-buckets-s3-tables) |
| Malware scanning of uploads (GuardDuty) | `tw-s3 scan` | Bucket page: Set malware scanning | [Malware scanning of uploads](#malware-scanning-of-uploads) |

## First steps after installing

This is for the command line. If you installed with apt and finished in your browser, the account is set up already: you
need only steps 1 and 2, to sign in as yourself in the terminal.

Nothing has happened in AWS yet. The whole path from here:

| Step | What it is for | Needed? | Changes AWS? |
|---|---|---|---|
| 1. [Install the AWS CLI](#1-install-the-aws-cli) | Amazon's own command line tool. Tidewater S3 uses it for one thing: signing you in | Yes, once per computer | No |
| 2. [Sign in to AWS](#2-sign-in-to-aws) | Lets the tool act as you, in one account you pick | Yes, about once a day | No |
| 3. [Set up the account](#3-set-up-the-account) | Makes a limited role for the tool, so it does not use all your own permissions | Yes, once per account | **Yes**, after you say `--apply` |
| 4. [Make your first bucket](#4-make-your-first-bucket) | A plan you read first, then the bucket | When you are ready | **Yes**, after you apply the plan |

**The one rule to remember:** a command that would change AWS shows you its plan first and stops. Only `--apply` or
`tw-s3 apply` makes the change.

At any point, ask the tool what is still missing. See [What the doctor tells you](#what-the-doctor-tells-you).

### 1. Install the AWS CLI

On Linux, go to your home folder:

```bash
cd ~
```

Install `unzip`, which a fresh machine may lack:

```bash
sudo apt-get install -y unzip
```

Download Amazon's installer (this picks the right one for your processor):

```bash
curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-$(uname -m).zip" -o awscliv2.zip
```

Unpack it and run it:

```bash
unzip -q awscliv2.zip && sudo ./aws/install
```

On macOS: `brew install awscli`. Windows is not supported yet.

**It worked when** this prints a version that starts with `aws-cli/2`:

```
aws --version
```

### 2. Sign in to AWS

You sign in through your browser with **IAM Identity Center**, Amazon's sign-in for people. No password or key is
stored on this computer: you get a pass that runs out after some hours. You need two things from your AWS account:

- your **AWS access portal URL**, like `https://d-1234567890.awsapps.com/start`, and the region it is in;
- a permission set that may manage IAM roles, for step 3.

No such sign-in in your account yet? Make it first: [Turn on sign-in for your AWS account](#turn-on-sign-in-for-your-aws-account).

The first time, make a **profile**: a name on this computer for "this account, with these permissions". This guide
calls it `home`.

```
aws configure sso --use-device-code
```

It asks, in this order:

| It asks for | Answer |
|---|---|
| SSO session name | `home` |
| SSO start URL | your access portal URL |
| SSO region | the region of Identity Center, like `us-east-1` |
| SSO registration scopes | press Enter |
| *(a link and a code appear)* | open the link in a browser **on any computer or phone**, type the code and allow it |
| Account, then role | pick the account to work in, and the permission set |
| Default region, output format | the region for your buckets, like `us-east-1`; press Enter |
| Profile name | `home` |

`--use-device-code` is what makes this work on a machine without a browser, such as a server you reach over SSH. On a
desktop you may leave it out.

**It worked when** the doctor says `ok` at "AWS sign-in", with the last digits of the account you meant:

```
tw-s3 doctor --profile home
```

When the pass has run out, commands say so. Then sign in again, with no questions this time:

```
aws sso login --use-device-code --profile home
```

### 3. Set up the account

The tool works best with a role of its own that may manage buckets but **never read your files**. Setup makes that
role, and two extras you may leave out:

| Part | What it is for | Cost |
|---|---|---|
| The role `tidewater-buckets` (always) | The tool switches to it, instead of using everything you may do | Free |
| `--log-buckets` | A bucket where S3 writes who used your other buckets | A few cents for the logs' storage |
| `--kms` | An encryption key of your own, needed for buckets marked confidential or restricted | About $1 a month per region |

First the preview. It only reads your account:

```
tw-s3 setup --kms --log-buckets --profile home
```

**What you see:** what it makes and what that costs, what the role may do and can never do, and "Dry run: nothing was
changed". Add `--details` to see the exact AWS calls and policies too. Check that the account at the top is the one you meant. If parts exist already, it
says so and makes only what is missing.

When you agree with it, make it. **This changes AWS:**

```
tw-s3 setup --kms --log-buckets --profile home --apply
```

It ends with settings lines that start with `role_arn`, `kms_keys` and `access_log_buckets`. The tool learns about its
new role from those lines, so save them in a file. Open one in your home folder:

```bash
nano ~/tw-s3.toml
```

Paste the lines, press Ctrl+O and Enter to save, and Ctrl+X to leave. Then tell the tool where the file is, for this
terminal and every new one:

```bash
echo 'export TW_S3_SETTINGS="$HOME/tw-s3.toml"' >> ~/.bashrc && . ~/.bashrc
```

(On macOS the file is `~/.zshrc`.)

Run the setup command with `--apply` once more. Now that it knows the key and the log bucket, it lets the role use them.

**It worked when** the doctor says `ok` at "The tool's role", "Encryption keys" and "Access logs":

```
tw-s3 doctor --profile home
```

More about what setup makes: [Set up an account (once)](#set-up-an-account-once).

### 4. Make your first bucket

Plan it and save the plan in a file. This changes nothing. Put your own name after `--owner`:

```
tw-s3 new --profile home --owner me --environment dev --sensitivity internal --plan-file first.json
```

| Choice | What it means |
|---|---|
| `--owner` | Who the bucket belongs to. It starts the bucket's name |
| `--environment` | `dev`, `qa` or `prod` |
| `--sensitivity` | How private the files are: `internal` uses S3's own encryption; `confidential` and `restricted` use your key |
| `--retention` | Left out here, so files are **kept until you delete them**. To have S3 delete each file by itself, give a number of days, or `short` (30), `standard` (365) or `long` (2,555) |

Read the plan. Then make the bucket. **This changes AWS**, and storing files in it costs money:

```
tw-s3 apply first.json --profile home
```

**It worked when** each step says it was done and the tool has read the settings back from AWS to check them.

Only trying it out? Delete the empty bucket again, with the name the plan showed. It asks you to type the name:

```
tw-s3 delete NAME --profile home
```

### What the doctor tells you

`tw-s3 doctor` looks at this computer and your sign-in, and names the next step for each part. It changes nothing.

```
tw-s3 doctor
```

| Word | Meaning |
|---|---|
| `ok` | Ready |
| `MISSING` | Needed. Do this first; the lines under it say how |
| `not set up` | Optional. The tool works without it |
| `not checked` | It could not look yet, usually because you are not signed in |

**Right after installing, two lines say `MISSING`: that is normal.** They are steps 1 and 2 above.

| Line | What it is | Needed? |
|---|---|---|
| Program, Command | The tool is installed and your terminal finds it | Yes |
| AWS CLI | Amazon's tool that signs you in (step 1) | Yes |
| AWS sign-in | Your pass for one account (step 2). Name the profile: `tw-s3 doctor --profile home` | Yes |
| Settings | Your settings file (step 3; with the package, `/etc/tidewater/s3/settings.toml`). Without one, the defaults count | After step 3 |
| The tool's role | The limited role from step 3 | Recommended |
| Encryption keys | Your own key, only for confidential or restricted buckets | Optional |
| Access logs | A record of who used your buckets | Optional |
| State folder | Where the tool keeps its notes on this computer, such as how to undo a change | Yes |
| Console pages | The web pages, once you run the [free console](#plug-into-the-free-console) | Optional |
| Nightly check | A check every night that your buckets' settings have not changed | Optional |

**With the apt package** it also looks at the service and at this computer's own AWS sign-in, which the setup in your browser
makes. The AWS CLI and your own sign-in are then optional: only `tw-s3` commands you type yourself need them. A few things only the
service's user may read. To look at those too:

```
sudo -u tidewater-s3 tw-s3 doctor
```

In a script: it exits 1 while something is missing, else 0. `--offline` leaves out its one AWS call, which asks whose
account your sign-in is for.

### Turn on sign-in for your AWS account

Once per AWS account, in the AWS console, as its administrator. Skip this if you already have an access portal URL.

1. Pick your home region, then **IAM Identity Center → Enable → Enable with AWS Organizations**. Account access needs
   the organization instance, even with one account.
2. **Users → Add user**: enter your username, email and name, choose the email invitation, then
   **Next → Next → Add user**. Accept the invitation in your email and set up MFA.
3. **Multi-account permissions → AWS accounts**: select the account, **Assign users or groups → Users**, select
   yourself, **Next**. Pick a permission set that may manage IAM roles. If there is none: **Create permission set →
   Predefined permission set → AdministratorAccess → Next → Next → Create**, go back to the assignment, refresh,
   select it, **Next → Submit**. That gives full control of the account, so use it for setup only.
4. Copy the **AWS access portal URL** from the Identity Center dashboard. Note the region from step 1 too: you are asked
   for both.

After step 3 above, you can give daily use less power: a permission set that allows only `sts:AssumeRole` on the
`tidewater-buckets` role. Keep a separate way to administer the account.

## Upgrading

Nothing updates by itself. **Settings > Updates** in the console shows each part with the version on this computer and the
newest one. On the command line, `tw-s3 --version` shows the version of S3.

### Upgrade with apt

**What to do:**

1. Read the changelog (CHANGELOG.md) for every version you will cross, above all **Breaking**. Before 1.0 even a small update can
   change how the tool works.

2. Update S3, the console and any other Tidewater tool. Nothing else on the computer changes, and nothing changes in AWS:

   ```bash
   sudo apt update && sudo apt install --only-upgrade 'tidewater*'
   ```

3. Sign in to the console again. An update signs everyone out.

**What you should see:** the new versions in **Settings > Updates**. Your settings and the tool's notes are kept.

**To go back**, run `tidewater-console rollback`. It changes nothing by itself. It prints the command that installs the versions from
before, if they can still be downloaded.

### After an upgrade

Most updates need nothing in AWS. If the changelog asks for the new setup file, update the stack: the Connect AWS guide
(docs/connect-aws.md), "Updating the stack of a connected install", has the steps. You stay connected.

If you set AWS up with `tw-s3 setup` and the changelog calls for new permissions, preview it with the same options you used originally.
Review the AWS calls before repeating with `--apply`. Make fresh plans before changing buckets. Rolling back
the software leaves AWS changes in place. See SECURITY.md for security updates.

## Set up an account (once)

Sign in to AWS as someone who may manage IAM (for example `aws sso login --profile NAME`), then:

<!-- fresh-install: s3-setup mode=live -->
```
tw-s3 setup --kms --log-buckets          # dry run: reads what is there, shows what it would make
tw-s3 setup --kms --log-buckets --apply  # makes only what is missing
```

- **The narrow role** `tidewater-buckets`: may list buckets, make and configure them, read their
  settings, turn request metrics on or off (only on the managed buckets setup found, named one by one, as many as fit in the role: setup names any it leaves out; run setup again after making a bucket), read the storage numbers in CloudWatch
  (GetMetricData), and delete an empty one. An explicit deny keeps it from reading, writing or deleting
  objects and from setting ACLs. Who may switch to it: whoever `role_trusted` names, and a computer
  with its own sign-in (`--machine-identity`). Empty: only the computer Tidewater runs on, when it has its own sign-in. If it has none,
  setup stops and asks for a name.
  A Deny in another policy wins over everything setup gives it. One in a bucket's policy or its KMS key's policy is said in the
  preview of a plan that would meet it, and apply then stops before its first call. One in an organization policy (SCP or RCP), a
  permissions boundary or a VPC endpoint's policy cannot be read beforehand: it is named when AWS refuses.
- `--kms`: a KMS key in each region of the settings that has none, rotated yearly, named by an
  alias so the next run finds it.
- `--log-buckets`: an access-log bucket in each region that has none: public access blocked, ACLs
  off, encrypted, TLS only, logs kept `log_retention_days`, writable only by the S3 log service for
  this account. Tagged so the nightly check leaves it alone. A setup that was cut off while making it (a network
  that dropped, say) is finished by running the same command again.

On a computer with the Debian package you need none of this: the console's first setup asks two questions, shows the
changes and makes them. This computer then signs in to AWS by itself, with a key that was made on it and never leaves it
(docs/machine-identity.md). `--machine-identity` does the same from the command line.

`--cost-tags` turns `Owner` and `Project` on as cost allocation tags in billing (see Cost tags and
savings tips).

It ends with the settings lines to add (`role_arn`, `kms_keys`, `access_log_buckets`). With
`role_arn` set, every other command signs in as you and then switches to the narrow role. Running
setup again makes nothing new, and puts back a role policy someone widened. `--offline` shows the
full plan without an AWS sign-in.

## Account defaults

All three options start off. Bucket-level public access protection always stays on.

- Setup with `--block-public-access` reads S3 Control once and plans to enable all four
  account protections if any are missing. **This can break existing public sites across
  all regions.** Review the JSON preview before applying. Setup uses the caller's
  `s3:GetAccountPublicAccessBlock` and `s3:PutAccountPublicAccessBlock` permissions.
  Omitting the option leaves the account setting alone.
- Set `kms_everywhere = true` in TOML to require a regional KMS key for every sensitivity.
  Configure `kms_keys` first. Keys and requests can incur charges. Checks flag managed
  buckets with weaker defaults. Changing encryption affects future writes and leaves
  existing objects alone. Setup's separate server access log destinations stay on SSE-S3.
- Set `account_regional_names = true` to create new buckets and new log destinations
  in the [AWS account regional namespace](https://docs.aws.amazon.com/AmazonS3/latest/userguide/gpbucketnamespaces.html).
  Enter a prefix or the full name ending in `-{account}-{region}-an`. The suffix
  counts toward 63 characters. Existing buckets keep their names. Keep existing log
  destinations in `access_log_buckets`. Use the locked SDK with BucketNamespace support.

## Bucket names

A new bucket's suggested name is `{scope}-{environment}-{region_short}-{code}`, like `crm-dev-use1-a7f3`:

- **scope**: who it is for. A **Project** bucket starts with the project's short name (`--project crm`);
  a **Personal** bucket starts with its owner's short name (`--personal`, the default), like
  `ana-ruiz-dev-euw1-k3x9`.
- **environment**: dev, qa, prod (the setting `environments`).
- **region_short**: the region in short, like `use1` (us-east-1), `euw1` (eu-west-1), `apse2` (ap-southeast-2).
- **code**: 4 random letters and digits, so two buckets for the same project stay apart. Bucket names
  are shared by every AWS account. Before anything is made, the tool asks S3 whether the name is free and
  refuses, in plain words, a name you already have, one another AWS account has, or one the tool deleted
  less than an hour ago in another region (S3 holds a deleted name there for a while). If S3 still refuses
  the name at the first step, nothing is made. The account number is no longer in the name.

The name stays editable: the New bucket form fills in the suggestion (it follows the fields until you
type in it), and `--name` on the command line names it yourself. The pattern is the setting
`name_pattern`; it must say who the bucket is for (`{scope}`, `{project}` or `{owner}`) and keep names
apart (`{code}` or `{account}`). `{environment}`, `{region}` and an older bucket's `{purpose}` may also
be used. Existing buckets keep their names (S3 cannot rename a bucket).

Tags: `Owner` (from the Owner field), `Scope` (`project` or `personal`), `Project` (project buckets
only) and `Description` (optional words: what it holds). Purpose is no longer asked for; buckets made
before keep their `Purpose` tag and the tool reads it as before. `tw-s3 change NAME --description "..."`
changes the Description.

## Plug into the free console

The tool has no web page of its own; the free Tidewater console (installed once, shared by every
tool) draws its pages from the tool's `/v1/` service.

<!-- fresh-install: s3-plug-in mode=live -->
```
tw-s3 install                    # dry run: what it would do
tw-s3 install --apply --dir units  # do it; also write the units for the service and the nightly check
```

`install` runs the shared `console ensure` step: it makes the token file the console and the tool
share (owner-only), looks for the console (`console_url`, then `TIDEWATER_CONSOLE_URL`, else
`http://127.0.0.1:21090`), starts it with its own command when none answers, and writes the tool's
plug-in file into the console's plug-ins folder. The first tool on a machine sets the console up;
later tools only plug in. Running it again changes nothing. A token file that is already there is
kept, but one others can read is made owner-only (with `--apply`), and one too short or unreadable is
refused with what to do (delete it and run install again), since serve and the console would refuse it. A console on another machine: add the
tool on that console's Operate > Services page.

Then keep the service running (the unit above does that for you):

<!-- fresh-install: s3-serve background mode=live wait=21101 -->
```
tw-s3 serve
```

## Uninstall

`tw-s3 uninstall` lists everything `tw-s3 setup` and `tw-s3 install` made, and the commands that
remove each, in a safe order. It never deletes anything, has no `--apply`, and makes no AWS calls: it
reads the settings (names come from there, so renamed roles and vaults are listed by their own names)
and looks whether the local files are there. Run the commands it prints yourself, one at a time.

```
tw-s3 uninstall                       # the list, with a command for each step
tw-s3 uninstall --json                # the same as JSON (kind tidewater-s3/uninstall)
tw-s3 uninstall --account-id ACCOUNT  # name this account (default: account_id, else the one in role_arn)
tw-s3 uninstall --stays-in-aws        # only what stays once the tool is gone from this machine
```

### Installed with apt

**Removing the program deletes nothing in AWS.** Your buckets, the stack `tidewater-s3`, the encryption key, and the log bucket if you made
one stay there until you delete them.

**What to do:**

1. If you want S3 out of your AWS account, [disconnect it](#disconnect-s3-from-aws) and delete its stack first.
2. See what is still in AWS, with the command that removes each part. This only makes a list:

   ```bash
   sudo -u tidewater-s3 tw-s3 uninstall
   ```

3. Remove S3 from the computer. In the console, open S3's page in Settings and press **Remove S3**. Or run one of these commands.

   This one keeps the settings, the notes and this computer's sign-in to AWS, which works until you delete the stack:

   ```bash
   sudo apt remove tidewater-s3
   ```

   This one deletes all three from the computer:

   ```bash
   sudo apt purge tidewater-s3
   ```

**What you should see:** Amazon S3 is gone from the console's menu. After a purge, apt lists what stays:

- **The system user `tidewater`.** The console and the other tools use it. When no Tidewater package is left, you can remove it with
  `sudo userdel tidewater`. A new install makes it again.
- **Lines in the system log.** Some name a bucket. The system clears them as they get old.
- **Anything made in AWS.** It stays until you delete it there.

**To start again from nothing**, disconnect S3 and delete its stack first: AWS refuses a second stack in the same account, because the
role `tidewater-buckets` already exists. Then run these two commands, and follow [Install](#install) again. You get a new setup
code, a new certificate and a new admin account:

```bash
sudo apt purge tidewater-s3 tidewater-console
```

```bash
sudo apt autoremove
```

A sign-in made by `tw-s3 setup` has no stack. The list in step 2 gives its parts one by one.

### Every part, in order

The order, and what each part is:

| # | Part | Where | Made by | How it goes |
|---|---|---|---|---|
| 1 | Service and nightly check units (`PLUGIN-serve.service`, `PLUGIN-check.timer`) | this machine | `install --dir`, `schedule` | `systemctl --user disable --now`, then remove the unit files |
| 2 | Console plug-in file, token copy and token file | this machine | `install --apply` | remove the files; the console drops the menu |
| 3 | S3 Storage Lens's free daily report (`tw-s3-free`) | AWS | `setup --log-buckets` | `aws s3control delete-storage-lens-configuration` |
| 4 | Cost allocation tags (`cost_tags`) | AWS billing | `setup --cost-tags` | set them Inactive (optional) |
| 5 | Account-wide Block Public Access | AWS | `setup --block-public-access` | best left on |
| 6 | Upload scanning role (only with `scan_buckets`) | AWS IAM | `setup` | `tw-s3 scan NAME off` first, then the role |
| 7 | Replication role (`replication_role_name`) | AWS IAM | `setup --replication` | `tw-s3 replicate NAME off` first, then the role |
| 8 | Backup vault in each region and backup role | AWS Backup, IAM | `setup --backups` | **holds your backups**: a vault goes only once empty |
| 9 | Runner user and its access key | AWS IAM | the console's Install button | key, policy, user |
| 10 | The narrow role (`role_name`) | AWS IAM | `setup` | after everything that still uses `tw-s3` |
| 11 | Organization read role (`org_role_name`) | management account | `setup --org-role` | its inline policy, then the role |
| 12 | KMS key in each region (`kms_alias` or `kms_keys`) | AWS KMS | `setup --kms` | **data encrypted with it is lost for good**: 30-day wait, cancellable |
| 13 | Access-log bucket in each region | AWS S3 | `setup --log-buckets` | **holds the logs and reports**: empty it, then delete it |
| 14 | Settings file and the console's saved values | this machine | you, Settings > S3 | take out the lines setup printed, or delete it |
| 15 | State folder (`state_dir`: checks, kept history) | this machine | `check --save`, `serve` | **the kept history cannot be read again** |
| 16 | Shared tag rules file | this machine | the first Tidewater `install` | only if no other Tidewater tool is left |
| 17 | The program | this machine | `uv tool install` | `uv tool uninstall tidewater-s3` |

(The list skips part 6 when `scan_buckets` is empty and part 4 when `cost_tags` is empty; the numbers
it prints follow what it lists.)

Not listed: your buckets and what `tw-s3` made on them (grants, access points, notifications,
backup plans, scanning, table buckets). They are yours and stay. Turn each off or delete it with its own
`tw-s3` command first, while the role is still there. A log bucket named in `access_log_buckets` that
setup did not make only got two policy statements (`S3InventoryReports`, `S3StorageLensReports`):
remove those and keep the bucket.

## S3 Express One Zone directory buckets

Use Express for data that can live in one Availability Zone. Losing the zone can
make that data unavailable. Overwrites and expiry are permanent because Express
has no version history. Keep another copy of anything you cannot recreate.

Preview a directory bucket offline from the project folder.

```bash
tw-s3 new --offline --kind express --zone use1-az4 --name example-cache --owner example --environment dev --sensitivity internal --retention 30
```

The name becomes `example-cache--use1-az4--x-s3`. Supply the base name only or
let the naming pattern choose one. The full name must fit 63 characters. The
zone ID must be available in the chosen region. The offline plan checks syntax
and that the zone belongs to the region (`use1-` zones for us-east-1, `euw1-`
for eu-west-1); AWS checks availability at creation. List each Express region explicitly
in `regions` so the regional check and delete command can find the bucket.

In **New bucket**, open **Advanced settings**, choose **High-speed bucket** and enter the
zone ID under **Data center**. Storage tiering moves to **Standard only** by itself (no storage moves). Data stays in Express One Zone. S3 blocks public
access and disables ACLs. The plan requires secure transport, sets SSE-S3 or
the region's customer-managed KMS key according to sensitivity, and tags the
bucket at creation. KMS needs the full key ARN of a key in the bucket's region,
not an alias or a bare key ID. The setup file and `tw-s3 setup` save the alias, and their role may not use
the key, so on such an install a high-speed bucket takes Standard encryption only. Object Lock,
network-only defaults, version settings and transitions are refused. Server
access logging is unavailable. The lifecycle can expire objects, shorten
expiry by folder and abort unfinished uploads.

**Buckets** filters by kind and **Overview** counts Express buckets. Storage
estimates use `express_cents_per_hundred_gb`: left at its default, each region has
AWS's own list price, and storing 100 GB costs about $11 a month in most of the US. Your own number counts in every region. Requests, transfer and KMS charges are extra.
The check reads tags through S3 Control and compares encryption, policy and
lifecycle with the recipe. It reports differences without generating repairs.
Delete requires the full name typed back and unchanged management tags.
S3 enforces emptiness when deleting, including unfinished multipart uploads.
The tool never opens an object session to inspect contents. The delete plan
reads S3's daily file count from CloudWatch instead and says when the bucket
was not empty at that count, before the name is asked. The count can be a day
or two old and leaves out unfinished uploads, so it is a warning: S3 decides.

The role may read the policy, encryption and lifecycle of every directory bucket in the account
(`s3express:GetBucketPolicy`, `s3express:GetEncryptionConfiguration`, `s3express:GetLifecycleConfiguration`), so at the level View
those Tidewater did not make show their settings too. It changes or deletes only the ones with Tidewater's tag. Access points of
directory buckets are not read.

Tested offline only. The setup preview includes the directory permissions.
IAM changes and sandbox verification require separate owner consent.

## Export a managed bucket as infrastructure code

Open **Export** on a bucket in the console to copy either document. The CLI defaults to
OpenTofu. OpenTofu and Terraform share the same native JSON configuration and import
blocks. Save it as a new file in an empty module directory.

```bash
tw-s3 export example-project --out main.tf.json
```

To work completely offline, use a checksummed plan with a full bucket recipe. This exports
the plan's expected settings only. Use a bucket name for the current configuration,
including any separate CORS, notification and replication settings. Partial plans are refused.

```bash
tw-s3 export --plan-file plan.json --format cloudformation --out template.json
```

To save every managed bucket, choose a new directory. Each bucket gets its own folder
with main.tf.json or template.json. Without an output path, a single export prints the
document and bulk export prints a JSON map of bucket names to document strings.
An output path that already exists is refused before anything is read. Saving is all or
nothing: a run that stops part way leaves no file or folder behind, so run it again with
the same path. `--all` passes over buckets removed while it runs and older bucket names
S3 still keeps (capitals, underscores); a refusal for one bucket names it. It leaves out buckets
where Tidewater manages only the tags, and names them in the terminal and at the top of each file.
When there are no others, it says so and makes no folder.

```bash
tw-s3 export --all --format terraform --out modules
```

Export reads configuration only. Keep files private because tags, policy grants and
destination identifiers travel with them. Check for drift and review the target account,
region and import preview before using the code. Import blocks assume the bucket already
exists. CloudFormation retains the bucket and policy on deletion or replacement. Use
resource import for an existing bucket. Export does not run an import or apply.

The documents include bucket guardrails, lifecycle, tags, policy, logging, default lock
retention and configured integrations. Referenced roles, keys, queues, access points
and destination buckets remain external. Objects and retention already set on individual
objects are excluded. Hand-written rules outside the tool's recipe may need manual work.

## Commands

```
tw-s3 new --owner sales --project crm --environment dev --sensitivity internal --retention standard
tw-s3 new ... --personal                 # a personal bucket instead: the owner's name starts its name
tw-s3 new ... --description "Nightly CRM exports"   # optional words for the Description tag
tw-s3 new ... --code a7f3                # keep the name a dry run showed (its 4 characters are random each run)
tw-s3 new ... --folder landing=30 --folder curated # folders, each optionally expiring sooner
tw-s3 new ... --layout lake              # a folder layout named in the settings
tw-s3 new ... --name my-own-bucket       # your own name instead of the suggested one
tw-s3 new ... --object-lock [--lock-days 30] # object lock, S3's governance mode (see Object lock)
tw-s3 new ... --plan-file plan.json      # save the exact plan
tw-s3 apply plan.json [--resume]         # make exactly that plan, once; read back, prove
tw-s3 undo FILE [--apply]                # take one apply back, from the undo file it wrote (see Undo an apply)
tw-s3 change NAME --retention 90 --add-folder exports=7 --tag Team=blue
tw-s3 grant NAME PRINCIPAL MODE [--folder PATH] [--plan-file FILE]
tw-s3 revoke NAME PRINCIPAL MODE [--folder PATH] [--plan-file FILE]
tw-s3 adopt NAME --owner ... [--project P | --personal] --environment ... --sensitivity ... --retention ...
tw-s3 stop-managing NAME                 # only Tidewater's own tags go; the bucket, its files and settings stay
tw-s3 delete NAME                        # empty managed buckets only; type the name back (no terminal: --confirm NAME)
tw-s3 empty NAME [--stop]                # S3 removes everything by lifecycle; type the name back (see Emptying a bucket)
tw-s3 limit NAME GB|off                  # the bucket's own size limit: alerts only, nothing blocked (see Size alerts)
tw-s3 sizes                              # each bucket's size against its limit (reads no AWS)
tw-s3 owners [--refresh]                 # the people and groups the Owner field offers (refresh reads Identity Center)
tw-s3 change NAME --owner ana-ruiz       # a new owner (Owner tag only; the name stays)
tw-s3 backup NAME daily|weekly|monthly|off [--days 35] # AWS Backup plan with its cost (see Backups)
tw-s3 replicate NAME DEST|off [--folder F] [--existing] # S3 copies new objects to DEST (see Replication)
tw-s3 copy-jobs NAME                     # why its replication fails or lags, and its one-time copies (see Replication)
tw-s3 notify NAME created TARGET         # see Event notifications
tw-s3 cors NAME read ORIGIN              # see CORS for web apps
tw-s3 access-point NAME add analysts --folder reports/ # see S3 Access Points
tw-s3 scan NAME on --folder incoming
tw-s3 network NAME only --vpce vpce-0a1b2c3d4e5f60718 # see Network-only access
tw-s3 tables new sales-lake --owner sales --environment prod --sensitivity internal # see Table buckets (S3 Tables)
tw-s3 storage NAME                       # see Storage class transitions
tw-s3 tiering NAME on                    # see Archive tiers and inventory reports
tw-s3 inventory NAME weekly
tw-s3 lock NAME --lock-days 30           # see Object lock on an existing bucket
tw-s3 who NAME                           # see Who can reach it
tw-s3 access NAME                        # see How to access a bucket
tw-s3 tips                               # see Cost tags and savings tips
tw-s3 reads                              # each bucket's last read from its access logs (see Forgotten buckets)
tw-s3 exposure                           # the Exposure score of 100 from the last check (see Exposure)
tw-s3 accounts [--refresh]               # the accounts All accounts covers (see All accounts from AWS Organizations)
tw-s3 history --metric cost --range all  # month-end values for the History card (see History by month)
tw-s3 export example-project --format tofu --out main.tf.json
tw-s3 check [--region us-east-1] [--fix-plan [--plan-dir DIR]]
tw-s3 regions                            # each region: KMS key, log bucket, what it can make
tw-s3 settings                           # the settings in effect
tw-s3 settings --upgrade [--apply] --settings home.toml # after an upgrade: turn lines no longer used into comments, with a copy
tw-s3 serve [--port 21101] [--open]      # the /v1/ service a console plugs into
tw-s3 serve --sample --open             # the same, with made-up data and no AWS (demos)
tw-s3 check --save                       # check, and keep the result for the service
tw-s3 schedule [--kind systemd|cron] [--dir DIR] # the nightly check's timer files
tw-s3 openapi                            # the service's OpenAPI document
tw-s3 setup [--block-public-access] [--kms] [--cost-tags] [--log-buckets] [--backups] [--replication] [--offline] [--apply] # what the tool needs in the account
tw-s3 setup --org-role                   # only the read-only role in the management account (see All accounts from AWS Organizations)
tw-s3 setup --machine-identity [--apply] # also this computer's own sign-in, with a key made here (docs/machine-identity.md)
tw-s3 setup --remove-machine-identity [--delete-machine-keys] [--disable-only] [--machine ID] [--apply] # take it away again
tw-s3 install [--console-url URL] [--dir DIR] [--sample] [--apply]   # plug into the free console
tw-s3 doctor [--offline]                 # what is still missing here, and the next step for each
tw-s3 uninstall [--account-id ACCOUNT] [--stays-in-aws]   # what setup and install made and how to remove each (removes nothing)
tw-s3 files crm-prod-use1-k3x9 reports/ --profile me   # files on your own sign-in (never the tool's role)
tw-s3 get crm-prod-use1-k3x9 reports/2026-11.csv --profile me
tw-s3 put crm-prod-use1-k3x9 ./notes.md notes/ --profile me
tw-s3 uploads crm-prod-use1-k3x9 --profile me   # uploads never finished, and what they cost
tw-s3 versions crm-prod-use1-k3x9 notes/plan.md --profile me   # one file's versions, and the one to restore
tw-s3 old-versions crm-prod-use1-k3x9 --profile me   # what earlier versions cost, and the rule that trims them
tw-s3 link crm-prod-use1-k3x9 reports/2026-11.csv --hours 24 --profile me
tw-s3 rm crm-prod-use1-k3x9 notes/notes.md --profile me      # a delete marker; the name typed back
tw-s3 restore crm-prod-use1-k3x9 notes/notes.md VERSION --profile me   # VERSION: the ID that rm gives, or tw-s3 versions
tw-s3 class crm-prod-use1-k3x9 reports/2026-11.csv GLACIER_IR --profile me
```
**How a plan reads.** Every plan (`tw-s3` dry runs, `check --fix-plan`, `setup`, the console's plan box) shows
what it does first, one plain line per AWS call ("Encrypt new objects by default with keys S3 manages"), then its
notes. With `--details` (always, in the console's plan box) it ends with **Details, the exact AWS calls in order**: each call numbered with its API operation, the reason the plan
file records, its service and its parameters exactly (a policy shown as the JSON it is). `--json` and the saved plan
file hold the same calls; their format did not change.

- **change** works on a bucket this tool manages: retention, sensitivity (up only, never down),
  folders, tags of your own. Logging follows the settings for the bucket's region, and anything
  found loosened is put back in the same plan. Dry run unless `--apply`. The bucket name is typed back when
  the plan deletes files or earlier versions, or clears unfinished uploads, sooner.
- **grant** and **revoke** preview the change unless applied. Use a role or user ARN or a
  twelve-digit account number. External principals require that account in the settings list
  `grant_accounts` (quoted strings, empty by default). Account access delegates to that account.
  The recipient may also need permissions there. The levels are a file system's: `read` (list, open and
  download), `write` (add, replace and delete, without opening or listing) or `read-write` (both), the same for
  every kind of grantee; or `replicate` (another account's replication role writes copies; see Replication).
  A deleted or replaced file keeps its earlier version for as long as the bucket's clean-up rule says (7 days unless you
  changed it), then it is gone for good; on a bucket where versioning is paused or off a delete is final. The plan says which, with
  the bucket's own number. No level can delete a version directly; an Admin can change the rules that clean up earlier versions.
  A new level replaces the one the same grantee had on the same folder, higher or lower, and the plan says so; `--keep-both`
  keeps both, and the plan then says what the other one still allows. A list is limited to the grant's folder. Use `admin` only for a whole bucket in this account: Read/write, plus
  changing everyday settings such as lifecycle (the clean-up rules) and CORS. Folder paths are literal and end at a slash.
  Omit the folder for the whole bucket. Revoke the exact principal, mode and scope. Overlapping
  grants and separate IAM permissions still apply. The bucket page offers the same actions.
- **Grants made before these levels keep exactly what they had**: a role's or single user's older `read`, `write`
  and `read-write` never listed and never deleted, and anyone's older `write` never deleted. They are listed as
  "Read, can't list", "Write, can't delete" and "Read/write, can't delete", checked and removed as before (`revoke` with the same
  words), and never changed by an upgrade or by another grant on the bucket. Giving the level again replaces the
  older grant with today's; the plan says so.
- Each grant uses one reserved TwGrant tag and one policy statement. Protect bucket tags like
  the policy. Nightly checks compare the two and report key grant drift. A bucket policy update
  replaces the policy with TLS and the recorded grants. Review any drift before applying.
  Revoke all grants before deleting or switching encryption.
- For KMS, configure the regional key and preview setup again for the role permissions. The
  key grant uses the bucket ARN encryption context with S3 Bucket Keys. S3 enforces the folder.
  Older objects without Bucket Keys and multipart writes may need additional permissions.
  If a key grant is missing, preview the same grant again. For a changed one, revoke and regrant.
  After an interrupted update, check again and repeat the intended action.
- **adopt** brings a bucket made some other way under the recipe, keeping its name. The plan's
  notes say plainly what it takes away: policy statements, lifecycle rules, ACL access (each grant in the
  bucket's ACL named, as S3 wants them removed first), public access, and that S3 will expire objects older than the retention.
  While such a grant is there, the apply of any plan that switches ACLs off stops before its first call and names it. With ACLs off,
  files other accounts uploaded become this account's. The bucket name is typed back when the plan starts to
  delete files or earlier versions.
  With `--only-tags` only its tags change, and its settings stay as you found them. From then on Tidewater refuses every
  change that would touch more of the bucket than you asked for, and the check counts those settings without calling them wrong.
  To bring its settings under the recipe too, run `tw-s3 adopt NAME` again without `--only-tags`.
- **check --fix-plan** shows, for each bucket that differs, the calls that would put it back;
  `--plan-dir` saves them as plan files for `tw-s3 apply`. Check itself never changes anything. The bucket name is typed back
  when the plan starts to delete files or earlier versions.
- **stop-managing** removes Tidewater's own tags from a bucket and changes nothing else: its files, its settings and your
  tags stay in AWS. The nightly check, its size and cost, and warnings about it stop. The plan says what AWS goes on deleting by
  the bucket's own cleanup rules, and names backups, notifications, malware scanning, replication and access points that stay
  on. It is refused while access given with Tidewater is there. Choose the bucket again with `tw-s3 adopt`.
- **delete** takes only an empty bucket this tool manages (no objects, earlier versions, delete markers
  or unfinished uploads), shows the plan, and needs the bucket name typed back (`--confirm NAME`
  for scripts). It never deletes objects; `tw-s3 empty` has S3 remove them first. It is also refused while
  the bucket is still in use, with the command that ends each use: access points, its AWS Backup plan, malware
  scanning, another bucket of the account that copies to it, or access logs the settings send to it. Every bucket of the
  account is asked whether it copies here, so planning takes longer in an account with many. What could not be
  read is said in the plan, and does not stop it.
- A plan for an existing bucket keeps the settings it was made from; `apply` refuses it if the
  bucket has changed since, so what was reviewed is what is made.

### Undo an apply

Every apply prints where its undo file is (`undo/` in the state folder, the newest 200 kept). `tw-s3 undo` with
that file (its path, or just its name) plans the way back: a plan like any other, a dry run unless `--apply`, with
the name typed back (`--confirm`) where the plan needs it, and with an undo file of its own. After an apply that
stopped half-way it takes back what was made. An undo that was itself cut off, by a network that dropped say, is finished
by running the same command again.

- **No room, no change.** An apply first writes its undo file and keeps some room on the disk for it. On a full or
  read-only disk it refuses and changes nothing. Should the disk turn read-only while it runs, the answer itself says
  what was made and how to go back. The service (`tw-s3 serve`) keeps that outcome in memory and writes it into the
  undo file once the disk works again; a command in a terminal has ended by then, so keep its answer.
- **Exact, or refused.** The plan must end with the settings as they were before that apply. If a setting that apply
  made has changed since, the file is out of date and undo refuses: undo the newest apply first.
- **Never loosens a bucket.** A raised sensitivity, an adoption and a repair are not taken back. What a change put
  back to the recipe on the way stays so, and the plan says which settings those are.
- **No way back**: letting a bucket go (manage it again with `tw-s3 adopt`), a deletion, object lock, a namespace in a table bucket. What S3 already removed, copies already
  made and the grants of a removed access point do not come back either; the plan names those grants.
- **Damaged or old files are refused** in one plain line, before AWS is asked: cut short, edited (the plan inside has a
  checksum and the rest must agree with it), another format, or another account's.

**The right account.** Settings that name their account (`account_id`, else the one in `role_arn`) are refused with
a sign-in for another one, such as the sandbox's profile with the lab's settings: every command and page says so
before anything is read or changed.

Every command takes `--json`, `--settings FILE` (or `TW_S3_SETTINGS`), `--profile NAME` and `--details` (with a plan:
also the exact AWS calls and policies). The
`--json` documents and their shapes: docs/json-output.md, with a JSON Schema file for each in
`schemas/`.
Any setting can also come from the environment as `TW_S3_` plus its name in capitals, which wins
over the file (`TW_S3_REGIONS=us-east-1,eu-west-1`; a table is JSON). The tool may make only
the S3 calls listed in `aws.py`; any other call is refused before it is sent.
`new` is a dry run unless `--apply`; `--offline` plans without AWS (the account ID is filled
in at apply). Exit codes: 0 ok, 1 refused or failed, 2 wrong usage, 3 differences found; with
`--json` every answer, errors and wrong usage too, is one JSON document whose `error` names the kind
(the table: docs/json-output.md, "Exit codes"). Every refusal and error, with what it means and how
to fix it: the list of errors (docs/errors.md).

<details>
<summary>Full command syntax</summary>

Use `tw-s3 --help` for the list or `tw-s3 COMMAND --help` for one command's options and
examples (they run as written against the sample's made-up buckets; put your own names in).
The shared options above are omitted here. Brackets mark optional arguments and braces list choices.

```text
tw-s3 new [--kind {general,express}] [--zone ZONE] --owner OWNER [--project NAME | --personal] [--description DESCRIPTION] [--purpose
    PURPOSE] [--code XXXX] --environment ENVIRONMENT --sensitivity SENSITIVITY [--retention RETENTION]
    [--region REGION] [--name NAME] [--folder F[=DAYS]] [--layout LAYOUT] [--storage CHOICE]
    [--old-version-days DAYS] [--upload-days DAYS] [--tag KEY[=VALUE]] [--object-lock [MODE]]
    [--lock-days DAYS] [--confirm NAME] [--account-id ACCOUNT_ID | --offline] [--plan-file FILE]
    [--apply]
tw-s3 apply [--resume] [--confirm NAME] PLAN
tw-s3 undo [--plan-file PLAN_FILE] [--apply] [--confirm NAME] FILE
tw-s3 notify [--folder FOLDER] [--plan-file PLAN_FILE] [--apply] [--confirm CONFIRM] bucket
    {created,removed} target
tw-s3 cors [--plan-file PLAN_FILE] [--apply] [--confirm CONFIRM] bucket
    [read|upload|read-upload|off] [ORIGIN ...]
tw-s3 replicate [--folder FOLDER] [--account ACCOUNT] [--storage-class CLASS]
    [--deletes] [--existing] [--plan-file PLAN_FILE] [--apply] [--confirm CONFIRM] bucket DEST
tw-s3 storage [--folder FOLDER] [--old-version-days DAYS] [--upload-days DAYS] [--count-files]
    [--plan-file PLAN_FILE] [--apply] [--confirm CONFIRM] bucket [choice]
tw-s3 tiering [--folder FOLDER] [--archive DAYS] [--deep DAYS] [--plan-file PLAN_FILE] [--apply]
    [--confirm CONFIRM] bucket {on,off}
tw-s3 inventory [--versions {current,all}] [--plan-file PLAN_FILE] [--apply] bucket
    {daily,weekly,off}
tw-s3 empty [--stop] [--plan-file PLAN_FILE] [--apply] [--confirm NAME] bucket
tw-s3 lock [--lock-days N] [--plan-file PLAN_FILE] [--apply] [--confirm NAME] bucket
    [MODE]
tw-s3 limit [--plan-file PLAN_FILE] [--apply] bucket GB|off
tw-s3 backup [--days DAYS] [--plan-file PLAN_FILE] [--apply] [--confirm CONFIRM] bucket
    {daily,weekly,monthly,off}
tw-s3 grant [--folder FOLDER] [--access-point AP] [--keep-both] [--plan-file PLAN_FILE] [--apply] bucket
    principal {read,write,read-write,replicate,admin}
tw-s3 revoke [--folder FOLDER] [--access-point AP] [--plan-file PLAN_FILE] [--apply] bucket principal
    {read,write,read-write,replicate,admin}
tw-s3 access-point [--folder FOLDER] [--mode {read,read-write}] [--vpc VPC_ID] [--plan-file PLAN_FILE]
    [--apply] [--confirm CONFIRM] bucket {add,remove,list} [AP]
tw-s3 scan [--folder FOLDER] [--plan-file PLAN_FILE] [--apply] [--confirm CONFIRM] bucket {on,off}
tw-s3 network [--vpce ID[,ID]] [--vpc ID[,ID]] [--plan-file PLAN_FILE] [--apply] [--confirm CONFIRM]
    bucket [only|any]
tw-s3 tables [--region REGION] [--owner OWNER] [--project NAME] [--code XXXX] [--tag KEY[=VALUE]]
    [--environment ENVIRONMENT] [--sensitivity SENSITIVITY] [--storage CLASS] [--unreferenced-days
    DAYS] [--noncurrent-days DAYS] [--no-file-removal] [--namespace NS] [--analytics] [--plan-file
    PLAN_FILE] [--apply] [--confirm CONFIRM] DO [ARG ...]
tw-s3 change [--owner OWNER] [--description DESCRIPTION] [--retention RETENTION] [--sensitivity
    SENSITIVITY] [--transition TRANSITION] [--confirm CONFIRM] [--old-version-days DAYS]
    [--upload-days DAYS] [--add-folder F[=DAYS]] [--remove-folder F] [--tag KEY[=VALUE]]
    [--remove-tag KEY] [--count-files] [--plan-file FILE] [--apply] NAME
tw-s3 adopt [--owner OWNER] [--purpose PURPOSE] [--project NAME | --personal] [--description
    DESCRIPTION] [--environment ENVIRONMENT] [--sensitivity SENSITIVITY] [--retention RETENTION]
    [--folder F[=DAYS]] [--layout LAYOUT] [--only-tags] [--plan-file FILE] [--apply] [--confirm NAME] NAME
tw-s3 stop-managing [--plan-file FILE] [--apply] NAME
tw-s3 delete [--confirm NAME] [--plan-file FILE] NAME
tw-s3 regions
tw-s3 export [--all] [--plan-file PLAN_FILE] [--format {tofu,terraform,cloudformation}] [--out OUT] [bucket]
tw-s3 check [--region REGION] [--fix-plan] [--plan-dir DIR] [--save]
tw-s3 serve [--host HOST] [--port PORT] [--open] [--sample] [--sample-buckets N]
tw-s3 schedule [--kind {systemd,cron}] [--dir DIR]
tw-s3 openapi
tw-s3 setup [--kms] [--block-public-access] [--backups] [--replication] [--org-role]
    [--log-buckets] [--cost-tags] [--machine-identity | --remove-machine-identity] [--delete-machine-keys]
    [--disable-only] [--machine ID] [--account-id ACCOUNT_ID | --offline] [--apply]
tw-s3 doctor [--offline]
tw-s3 uninstall [--account-id ACCOUNT_ID] [--stays-in-aws]
tw-s3 install [--console-url CONSOLE_URL] [--dir DIR] [--apply] [--sample]
tw-s3 copy-jobs bucket
tw-s3 who [--check-again] bucket
tw-s3 access bucket
tw-s3 tips
tw-s3 reads
tw-s3 exposure
tw-s3 accounts [--refresh]
tw-s3 history [--metric {data,cost,objects,requests}] [--range {90d,1y,all}]
tw-s3 sizes
tw-s3 owners [--refresh]
tw-s3 settings [--upgrade] [--apply]
tw-s3 files [--sample] [--versions] [--encryption] [--metadata] [--checksums] [--object-lock] [--replication] [--acl] [--limit N] [--after MARK] [--search WORDS] [--tag KEY[=VALUE]] [--agree-to-pay OWNER] bucket [FOLDER]
tw-s3 get [--sample] [--version ID] [--overwrite] [--agree-to-pay OWNER] bucket KEY [DEST]
tw-s3 put [--sample] [--resume] [--part-size MB] bucket FILE [KEY]
tw-s3 uploads [--sample] [--limit N] bucket [FOLDER]
tw-s3 versions [--sample] [--at TIME] [--limit N] [--after MARK] bucket KEY
tw-s3 old-versions [--sample] [--file KEY] [--days N] [--limit N] bucket [FOLDER]
tw-s3 link [--sample] [--hours N] [--version ID] bucket KEY
tw-s3 rm [--sample] [--folder] [--for-good] [--confirm KEY] bucket KEY
tw-s3 restore [--sample] [--for-good] [--deleted NOTE] bucket [KEY] [VERSION]
tw-s3 class [--sample] [--apply] bucket KEY CLASS
```

</details>

## The service (`tw-s3 serve`)

The tool has no web page of its own. `tw-s3 serve` runs a small JSON service with the
console plug-in contract's fixed endpoints (`/v1/health`, `/v1/plugin.json`, `/v1/status`,
`/v1/needs`, `/v1/agents`, `/v1/pages/...`, `/v1/forms/...`, `/v1/plan`, `/v1/apply`), described
in `openapi.json` (`/v1/openapi.json` too); the shape of every page and answer is in
`schemas/`. A console draws its pages from the data:

- The Overview shows the buckets' size by storage class, objects and an estimated monthly cost
  (storage at list prices) for the last 30 days, from the free daily S3 storage metrics in
  CloudWatch (the service reads once a day, `stats_refresh_hours`, page open or not; reading costs about a cent per thousand numbers), plus each guardrail's state from the last check and recent activity.
- **Outside Tidewater** marks successful S3 bucket changes in amber. The saved nightly check
  reads free CloudTrail management history for up to 90 days in regions with managed buckets.
  The setup role needs `cloudtrail:LookupEvents`, which can read regional account history.
  The check examines up to 5,000 recent write events per region across services and keeps
  only activity summaries for buckets in the check. It skips failed calls, object events,
  the tool's role session and requests carrying its client marker. Older direct sign-ins
  without that marker can appear as outside changes. An incomplete history warning means
  a lookup failed or hit the limit. A failed lookup leaves the previous results in place.
- Request metrics (requests, refused requests, S3 errors) can be turned on per bucket from its
  page. They cost up to about $4.80 a bucket a month (`request_metrics_cents_per_month`), which
  the plan says before anyone confirms; turning them off stops the charge.
- its own menu entry, Amazon S3 under the AWS heading (setting `menu_label`), holding the tabs Overview (summary), Buckets
  (list; a row opens the bucket's page, read live) and Regions (list); a New bucket request with
  its form; an S3 nightly check agent row, with its own page (`/v1/pages/check`: the last check's figures, the
  latest checks, and "How it works", the check's steps and what it never does, which the console draws on the agent's page); a Now
  box line; Needs you items for buckets that differ, offering the repair plan or "not now", and for one whose files S3 cannot copy to
  another bucket ("A backup failed"; AWS Backup's own jobs are not looked at); each item says what its
  button on Home opens (`button`) and whether something does not work now (`tone`: `broken`, else `attention`),
  and since when it is so where that is known (`since`; with `since_or_before` true that is when it was first seen).
- `GET /v1/pages/broke`, for the console's Weekly summary: what broke in the last 7 days, from when to when and why: a failed
  sign-in to AWS, an encryption key S3 cannot use, or files that are not copied. The nightly check and the service note it in
  `broke.json` in the state folder; AWS is not asked. What is not known is said, never counted as fine.
- `/v1/plan` makes the same plan as the command line and returns it sealed; `/v1/apply` makes
  only a plan this service showed in the last 7 days (kept in `previewed.json` in the state folder)
  that comes back unchanged (its checksum), and a delete only with the bucket name
  typed back. A plan built elsewhere, even with a good checksum, is refused: plan it again. What the console does between the two is the console's business.
- Who is calling: every endpoint but health, plugin.json and openapi.json needs the header
  `X-Tidewater-Person: v1.<payload>.<signature>`: the person and their roles, valid for at most
  five minutes, signed (HMAC-SHA256) with the token in `token_file`, which only the console
  and the tool hold (readable by its owner only). S3 is only for the
  console's admins, who may do everything here: the header has to say `roles: ["admin"]` and `team: true`. Anybody else is refused,
  reads too, also the `viewer` and `editor` of an older console.
  While no page is open the console can ask what needs somebody, for its messages, with a header of its own (`v1-needs.`). It
  opens `GET /v1/needs` and nothing else, whatever is written in it, and gives each item's id, kind, title and reason. The
  answer comes from the last check, so AWS is not asked. S3 itself sends no message.
  `--open` runs without a token, for lab use, and listens on this machine only.
- Odd requests get one plain JSON line, never a crash or a stack trace: a body that is not a JSON
  object (or holds NaN, numbers too large, nesting too deep) is 400; a wrong or malformed person header 401;
  a Content-Length that is not a whole number 400, over 1 MB 413, a body in chunks 411; a caller that sends
  nothing for 30 seconds is let go (408). `/v1/apply` names its undo note inside the state folder
  (`undo/...json`); the command line prints the full path.
- A restart (or a crash, or a power cut) during an apply or a reading of the storage numbers: when the service starts,
  and every ten minutes after, it finds what was left half-done. The apply's undo note then says which calls were made,
  which one may or may not have been and which never were; the bucket's history, the Now box and Needs you say so too.
  When the disk turned read-only or filled up during the apply, that note stopped there and more may have been made:
  the note and Needs you say to look at what is there first. That is for a service that was started again meanwhile. One
  that kept running knows what it made: at its next look after the disk works again (every ten minutes) it writes the
  true outcome into the note, with `written_later` and the time, also over a "stopped" another `tw-s3` wrote there in
  between, and the Needs you item goes.
  Nothing is repeated by itself, and the same plan sent again is refused until it is planned again (a new bucket's plan
  finishes the bucket without making it twice). A reading cut short keeps the last whole numbers and is made again.
- Pages and the Now box read the last check (`tw-s3 check --save`, in `state_dir`), which
  every apply through the service also updates.
- The service reads the AWS sign-in again while it runs: the tool's role keys are renewed from
  the machine sign-in as it is on disk at the time (an hourly Roles Anywhere helper, an SSO login,
  a rotated key), and without a role the own sign-in is read again about once a minute. No restart
  is needed when the machine sign-in is renewed. Settings > S3 shows a **Sign-in** status line with
  the session's age (how old the keys in use are, when they run out, how often they were renewed
  since the service started) and, in plain words, a renewal that failed.

**Stopgap watchdog.** Before this, an hour-old `tw-s3 serve` could keep run-out keys and answer 502
until restarted, so some machines run a watchdog timer that restarts the service after a 502
(`tw-s3-signin-watchdog.timer` on the lab machine). With this version it is no longer needed: once
the Sign-in line has shown keys renewed at least once with no restart (and the watchdog's own log
shows no restart for a day), switch it off on that machine:

```
systemctl --user disable --now tw-s3-signin-watchdog.timer
```

Turning it back on is `systemctl --user enable --now tw-s3-signin-watchdog.timer`.

The nightly check, with the apt package: the service runs it itself, right after the setup and then at `check_time`. Without the package:
`tw-s3 schedule` writes a systemd user timer (or a cron line) that runs
`tw-s3 check --save` at `check_time`; it never installs anything. `tw-s3 install --dir DIR` writes the
same timer beside the service's unit, with the same `--settings` and `--profile`, so the check signs in
the way the service does. Without a timer the last check only gets older; the Now line says so when the
machine has systemd user units but no `buckets-check.timer`. The cron line writes to `check.log` in `state_dir`;
each check leaves only the last 14 nights there (and at most 5 MB of earlier ones), also for a line installed
before this limit. The same files are in
`examples/`. To install the systemd ones, in the folder with the files:

```
mkdir -p ~/.config/systemd/user
cp buckets-check.service buckets-check.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now buckets-check.timer
```

### Sample mode

<!-- fresh-install: s3-sample-plug-in mode=sample -->
```
tw-s3 install --sample --apply   # plug the sample into the console, under the id s3-sample
```

<!-- fresh-install: s3-sample background mode=sample wait=21101 -->
```
tw-s3 serve --sample
```

`tw-s3 serve --sample` (or the setting `sample = true`, also `TW_S3_SAMPLE=true`) serves made-up data
for demos and needs no AWS account: every tab, every bucket page and form, Needs you, the Now box, the
agent row, and plan and apply. Nothing reaches AWS: the made-up account lives in memory, no AWS session
is ever made, and every made-up call still passes the tool's allow-list. Applying a plan changes only the
made-up account (and is read back like a real apply), so a demo can be clicked through end to end. It
starts fresh each time, in a new temporary state folder (removed when it stops); the real `state_dir`
is never touched.

The first command plugs the sample into a console (`tw-s3 install --sample`, or the setting `sample = true`;
without `--apply` it is a dry run): it plugs in under the id the sample serves as, `s3-sample` (not
`buckets`), so the console's token is accepted and it can sit beside a real install; with `--dir` the unit
runs `tw-s3 serve --sample`.

What it shows: ten managed buckets including an Express directory bucket in us-east-1 and eu-west-1 (with backups, replication, CORS, archive
tiers, a read grant and request metrics on some), two unmanaged ones, a month of storage numbers, last
night's check (one bucket changed by hand), one bucket over its size limit, one being emptied, the last 24
hours of activity, savings tips, and two member accounts under All accounts. Group grants are on in the
sample (`group_grants`, off by default in a real install), with made-up sign-in roles mapped to two of the
three made-up groups (Finance has none, so Add access shows why it cannot be picked); turning the switch off
in the sample's Settings lasts until it stops. The summary page says
"Example data". The plug-in id is `s3-sample` (unless `plugin_id` is set), so it can sit beside a
real install in the same console; give it its own `--port`. Account numbers are AWS's documentation
examples and websites are example.com.

On the command line (`--sample`), the two made-up buckets with object lock on hold one more made-up file,
`closed/2026-q3-ledger.csv`, under retention and a legal hold, so `--object-lock` has something to show; the other
made-up files have no lock.

To try the console with thousands of buckets, add `--sample-buckets N` (up to 5000): N more made-up
buckets made by the tool's own plan (owners from the made-up people and groups, 20 projects, both regions,
every environment, 0.4 to 250 GB each, every 50th with a `logs/` folder of 450 files). With 2,000 it starts in about 5 seconds and the Overview answers in about a second.

```
tw-s3 serve --sample --sample-buckets 2000
```

### Home feed

The Overview (the first summary tab) is what the console's Home shows for S3. The manifest asks to
lead Home with it (`home: {lead: "<plugin_id>-overview"}`; set `home_lead = false` to leave the lead
to another tool). The page carries:

- `hero`: Home's lead card. Total size in GB with the last 30 days as a trend line, this week's change
  and the check's line, the last check's tone, and up to three tiles (Buckets, Est. monthly cost, Over
  size limit or Possible saving). Before there are storage numbers it is the bucket count;
- `timeline`: Last 24 hours, one lane for the nightly check and one for changes applied through the
  tool; each span runs from when the work began to when it ended (at least a minute, so it shows);
  totals count the changes and checks;
- `activity`: the same work as a list, newest first, with times;
- **Needs you**: `asks` gives how many items wait (`/v1/needs`), with a plain line and its tone.

### All accounts

To add the **All accounts** tab, set `org_accounts` in the service's private TOML file.
Use a table mapping short lowercase labels to quoted twelve-digit account numbers.
Include every account you want listed, including the home account. Keep this list up to
date as accounts join or leave; no Organizations permissions are needed. Or let AWS Organizations
keep it (below).

The service sign-in must be able to assume the tool's `role_name` in each listed account.
Each role must trust that sign-in. Every refresh verifies each role's identity and lists
all pages of general purpose buckets. Empty and unavailable accounts have separate rows.
The tab is for the console's admins, as all of S3 is.

#### All accounts from AWS Organizations

With `org_accounts_from = "organizations"` the tab reads the account list from AWS Organizations
(`ListAccounts`, read only) instead of keeping it by hand. The call is made from the organization's
management account or a delegated administrator, through a read-only role there (setting
`org_role_arn`; empty: the service's own sign-in). The list is kept in the state folder and read
again daily (`org_refresh_hours`); a failed read is tried again after an hour and the last list
read is used meanwhile, with the reason on the page.

- `org_accounts` stays as the fallback and wins where both name an account: its label is used.
  Other accounts are labelled from their names in Organizations (lowercase, hyphens).
- Suspended and closed accounts (and those being closed) are left out and shown as such.
- Only each account's number, name and state are kept: never its email address.
- `tw-s3 accounts [--refresh]` prints the list (`--json` too); `--refresh` reads Organizations now.
  When the settings name an account (`account_id` or `role_arn`), it reads only on that account's sign-in,
  or on the management account's when `org_role_arn` is set.
- `tw-s3 setup --org-role` prints the steps and the dry-run plan for the read-only role (setting
  `org_role_name`; it may only list accounts), trusted by `org_trusted` (else `role_trusted`).
  Run it signed in to the management account; it makes the role there only with `--apply`. Each
  listed account still needs the tool's role (`role_name`) trusting the service's sign-in.

Open a managed bucket to preview changes. The forms carry its account label to
`/v1/plan` as `account`. Apply selects the role from the account number in the sealed
plan. The recipe settings are shared across accounts. Check regional key and logging
targets before confirming changes. Overview, nightly checks and the standard Buckets
tab still cover the service's primary account.

## Settings in the console (Settings > S3)

The manifest's `settings` (contract v1, section 5) gives the console a **Settings > S3** page for the console
team: nine cards (Owner list, Groups, Regions, Bucket names, New bucket defaults, Rules for every bucket, Nightly check, In the
console, Numbers and costs), each edited in a pop-up card and saved one card at a time through `PUT /v1/settings`.

- **Where saves go**: `console-settings.toml` in the state folder (owner-only). It is read after the settings file
  and before `TW_S3_*` variables, so the hand-written settings file is never rewritten; a setting fixed by a
  `TW_S3_*` variable is refused on its field ("change it there"). Only the keys the page shows are read from it.
- **Checks**: each value by its kind, then the tool's own rules (the same as for the settings file); problems come
  back on their fields (422). A save after someone else's is refused (409).
- **Settings that change AWS wait for a yes** (marked "Asks you first" in the console): cost allocation tags,
  own encryption key for every bucket, earlier versions and unfinished uploads days. Saving one
  only records it: the page shows "Waiting for your yes in Needs you" and Needs you asks "Use the new ...?". Yes saves
  it; AWS still changes only through each bucket's own repair plan (recipe settings) or `tw-s3 setup --cost-tags`
  (billing), each confirmed first. No drops it. The tool never applies such a change by itself.
- **New settings**: `default_environment`, `default_sensitivity`, `default_retention` (what New bucket starts
  with) and `request_metrics_offer` (false: bucket pages stop offering paid request metrics, and a plan to turn
  them on is refused; turning them off is always offered).
- **Status lines on top** (status only, never actions): the tool's role against what this version needs, from the
  last `tw-s3 setup` run (it now keeps `role-check.json`: permissions the preview adds, and ones added by hand that
  it would take away); the Owner list from Identity Center; the shared tag rules; regions without an access-log
  bucket; the nightly check's timer when it runs at another time than `check_time`; where saves are kept.
- **Owner list, you once**: the Identity Center list also keeps one-way fingerprints of each user's user ID, sign-in name and
  addresses, so the signed-in person is matched to their directory entry and shown once, as "NAME (SIGN-IN NAME, you)".
  A list kept by an earlier build is read again.

## What every general purpose bucket gets (fixed, never a setting)

Public access blocked (all four switches), ACLs off (bucket owner enforced), default
encryption (a KMS key in the bucket's region for the sensitivities that need one, refused
rather than weakened when there is none), versioning on, a policy refusing connections
without TLS 1.2 or newer, lifecycle (earlier versions, unfinished uploads, and files when you give a number of days), tags, and
access logging when the region has an access-log bucket. It reads only the free Storage Lens report, the access logs and the inventory reports' manifests in the access-log bucket, never writes or deletes
objects, and deletes a bucket only when it is empty and its name is typed back.

Folders are prefixes, recorded in the bucket's `Folders` tag; a folder's own expiry is a
lifecycle rule on its prefix and can only be shorter than the bucket's (S3 keeps the shorter
of two expiry rules). A folder inside another on the list is refused, naming both. No placeholder objects are written.

## Files and share links (your own sign-in)

Open a bucket as a read-only Windows or Mac drive with rclone and SSO: docs/drive-mapping.md.

`tw-s3 files`, `get`, `put`, `link`, `rm`, `restore` and `class` work on the files in a bucket with **your own
AWS sign-in** (`--profile`), never with the tool's role: that role never reads, writes or deletes objects, and
the commands refuse to run if the sign-in turns out to be one of the tool's own roles. What you can do is what
your own access allows (an owner grants it with `tw-s3 grant` or the Access card).

- `tw-s3 files NAME [FOLDER]` lists folders and files (name, size, storage class, modified), up to 1,000 a
  page (`--limit` for fewer). When there is more it says it stopped at the limit and prints the `--after` mark of the
  next page; `--search` looks at one page at a time. `--versions` lists every version and delete
  marker (needs version listing, which Read/write and Admin have) and whether the file is deleted now; a file with more
  versions than fit says "on this page" beside its count.
- A **delete marker** is what S3 puts on top of a deleted file: it only says the file was deleted then, holds nothing, and the
  versions under it stay. A bucket or folder where every file is deleted is `(empty)` in a normal listing, with a line that S3 still
  keeps something of the deleted files and the command that shows them (`only_deleted` in `--json`; one more small request, only for
  an empty listing, and it needs version listing). `get`, `link`, `rm` and `class` of a deleted file say since when it is deleted and
  give the command that brings it back; a marker's own ID given to `get` or `link` is answered with the version to take instead.
- A **folder marker** is an empty file whose name ends in a slash, like `reports/`; the S3 console makes one for a new folder. It is
  listed as the folder, not as a file in it, and a folder with only its marker is `(empty)`. With `--versions` it is the line
  `(the folder itself)`, so a deleted one can be restored. `rm` of a folder's name deletes only the marker; `--folder` deletes the files
  too and says how many of them are markers. A clean-up rule removes markers like other files: `--count-files` says how many.
- A file in Glacier Flexible Retrieval or Glacier Deep Archive is listed as archived, with its restore under way, or
  restored and until when. `get`, `link` and `restore` refuse an archived file, say how long a restore from the archive
  takes and about what it costs for that file (list price), and give the AWS command for it; the tool never starts one itself. S3's listings do not say whether an
  Intelligent-Tiering file is in one of its archive tiers: `get`, `link` and `restore` do. Glacier Instant Retrieval
  files read at once, like any other.
- `--object-lock` shows the retention mode, end time and legal hold that S3 reports for each file or,
  with `--versions`, each version. Missing details can mean your sign-in cannot read them. This uses one
  metadata request per file or version, shared with `--encryption`. Delete markers need no request.
  Neither lock nor hold blocks `rm`, `rm --folder`, `restore` or `class`, as these only add a delete marker or a copy.
  What is blocked is deleting that version for good, for clean-up rules too; the commands say so and until when: the end
  of its retention, the removal of its hold, or both. A legal hold stays with the original and is never on the copy.
  `restore` says which default lock the copy got, or that none shows on it. It says so for a version that nothing protects too:
  where the bucket has a default lock the copy is locked, and cannot be deleted for good until its retention ends (one small request).
- `--encryption` says how each listed file (each version, with `--versions`) is encrypted: S3 managed, a KMS key and which
  one, dual-layer KMS, a key its uploader keeps (SSE-C), or not encrypted. A file keeps the encryption it was written
  with, so after a change of the bucket's setting older files can differ from it. S3's listings leave this out, so it takes
  one small request for each file or version: at most 1,000 a page, under a cent.
- `--metadata` shows each file's (each version's, with `--versions`) content type, content encoding, cache control and
  user metadata, as S3 keeps them. User metadata keys come back in lower case, whatever case they were written with; values
  keep their case. S3 keeps user metadata as plain ASCII, at most 2 KB in all: a value written with accents or other
  characters (in the S3 console, say) comes back encoded, as `=?UTF-8?Q?caf=C3=A9?=`, and is shown and copied as that text. It shares the one
  metadata request with `--encryption`, `--object-lock` and `--replication`. `restore`, `restore --deleted` and `class`
  keep all of a file's content headers and user metadata on the copy, including a copy over 5 GB made in parts. Such a copy
  must send them again with the tags, so it is refused before it starts when they are together over S3's 8 KB for one request.
- `--tag KEY=VALUE` lists only the files of this page with that tag, `--tag KEY` those with the key and any value, and
  `--tag KEY=` those with the key and no value. Give it again for more tags: a file must have them all. Capitals and
  spaces count, as in S3; when nothing matches, tags that come close are named. With `--versions` a file is listed when one
  of its versions has the tags. S3 cannot list by tag, so this takes one small request for each file or version on the
  page, and files inside folders are not looked at: name the folder. It needs `s3:GetObjectTagging` on your own sign-in
  (`s3:GetObjectVersionTagging` with `--versions`); files whose tags you may not read are counted and named, as they may
  match too. Directory buckets have no file tags.
- `--acl` shows each listed file's own ACL (each version's, with `--versions`): who it lets in beside its owner, and what
  they can do. A file whose ACL lets in anyone, or anyone with an AWS account, is flagged `OPEN TO ANYONE` in its row and
  named under the listing, with whether the bucket's Block Public Access stops it. Only where ACLs are on for the bucket:
  where they are off no ACL counts, so none is read and the listing says so. S3's listings leave ACLs out, so this takes one
  small request for each file or version on the page, and files inside folders are not looked at: name the folder. It needs
  `s3:GetObjectAcl` on your own sign-in (`s3:GetObjectVersionAcl` with `--versions`); files whose ACL you may not read are
  counted and named, as they may be open too. Another account's file shows its ACL only when that account allows it.
  Nothing is changed: tw-s3 never sets an ACL.
- `--checksums` shows the checksum S3 keeps for each file (each version, with `--versions`), as S3 writes it: SHA-256, CRC32,
  CRC64NVME (what S3 adds by itself) or another, and whether it is of the whole file or of the parts it was sent in. One of parts
  changes with the size of the parts, so two copies of a file can have different ones. It shares the one metadata request with
  the options above; for a file with a KMS key S3 tells it only while that key works, to
  someone who may use it. `restore`, `restore --deleted` and `class` keep the kind of checksum a file has, also over 5 GB, and compare the copy's with the
  original's, or with those of the parts S3 copied. A copy of 5 GB or less of a file sent in parts gets one of the whole file, which
  cannot be compared with the old one. A copy that differs is an error (exit code 1), with what to run; nothing is deleted.
- A file encrypted with a key its uploader keeps (SSE-C) is listed with its size, class and date like any other. S3
  describes, reads or copies it only for someone who sends that key, and tw-s3 does not take or keep keys: `get`,
  `link`, `restore` and `class` say so plainly, change nothing, and say what whoever has the key can run instead. `rm`
  deletes it, as a delete needs no key. With `--metadata`, `--checksums`, `--object-lock` or `--replication` such a file also shows
  its encryption, as that is why its other details are missing.
- `--replication` says whether S3 copied each file (each version, with `--versions`) to the other bucket: copied, waiting,
  failed, itself a copy, or not set to be copied, and under the list what that means and what to do. It shares the one
  metadata request with the three options above. See [Replication](#replication).
- Names can have spaces, accents, plus signs and any other character: put quotes around them in a shell. They go to
  S3 exactly as typed, at most 1,024 bytes. `put` drops a slash in front of KEY; `files /FOLDER` opens `FOLDER`
  unless the bucket really has names that start with a slash.
- `tw-s3 get NAME KEY [DEST]` downloads, checking the bytes against the checksum S3 keeps (SHA-256, SHA-1, SHA-512,
  MD5, CRC32, and up to 16 MB CRC32C and CRC64NVME); a file that does not match is not kept. A file that was uploaded in parts is compared part by part, which takes one small request more, or one for each
  part when they differ in size. When S3 gives no checksum that can be compared, only the length is checked, and the command says
  so and why. An ETag is never used for this: for a file in parts or with a KMS key it is not a checksum of the content. `--version ID` gets an older version. It reads only buckets of the account you are signed in to. When S3
  refuses and the bucket may be another account's, the refusal explains Requester Pays and how to agree to pay
  (`--agree-to-pay`); tw-s3 never agrees by itself. See [Requester Pays and transfer acceleration](#requester-pays-and-transfer-acceleration).
- `tw-s3 put NAME FILE [KEY]` uploads with a SHA-256 S3 checks on arrival, in parts above 64 MB (also over a file that had
  another kind of checksum). The SHA-256 S3 says it
  keeps is then compared with your file's. When they differ, the command says so, ends with exit code 1 and does not count the file as
  sent; run it again. It deletes nothing. The bucket's own encryption applies; a file
  already there is kept as an older version (while versioning is on, as it is on every bucket this tool manages).
  When an upload in parts is cut (the connection, a run-out sign-in, Ctrl-C), S3 keeps the parts it has, the command
  says how much that is, and gives the line that carries on: the same command with `--resume`. It compares each part S3 has
  with your file and sends only the rest, so a file you changed in between still arrives whole. Do not resume an upload
  that is still running somewhere else. An upload S3 refuses (no access, say) is stopped and its parts are cleared.
  `--resume` needs `s3:ListBucketMultipartUploads` on the bucket and `s3:ListMultipartUploadParts` on its files; of the
  grants `tw-s3` makes, none gives a person both.
  `--part-size MB` sets the size of the parts. S3 takes 5 MB to 5 GB a part and 10,000 parts, so files up to 48.8 TB; what
  does not fit is refused before anything is sent, with the size that does. Each part is held in memory while it is sent.
  Of a file in parts that is still being written to, `put` sends what was there when it began, and says so.
  A file in parts that changes on your computer while it is sent, other than by growing at its end, does not count as sent:
  the command says so, ends with exit code 1, and S3 does not put the parts together, so the file in the bucket is as it was.
  Run it again once nothing writes to the file.
- `tw-s3 uploads NAME [FOLDER]` lists the uploads that were never finished, the biggest cost first: how many parts S3 has, their
  size, when they were started and what they cost a month at list prices. No list of files shows them. It asks S3 once for
  each upload, at most `--limit` (100). It says when the bucket's rule clears each one (the days count from the start of the
  upload, so one still running is cleared too), or that no rule does: then the parts stay, and are charged, until someone clears them.
  Reading the rules needs `s3:GetLifecycleConfiguration`; without it the command says so. It clears nothing itself, and names
  the AWS command that clears one at once.
- `tw-s3 versions NAME KEY` lists the versions and delete markers of one file, newest first, 50 a page (`--limit`, up to 1,000), and gives
  the command that brings the newest older one back. It is made for files with thousands of versions: each page is one request to S3,
  and `--after` with the mark it prints opens the next. `--at 2026-12-01` finds the version that was the file when that day ended,
  and `--at "2026-12-01 14:30"` at that time, in your machine's time zone; it looks through a thousand versions a request. When the
  file was deleted then, it says so and names the version from before. It needs `s3:ListBucketVersions` and changes nothing.
- `tw-s3 old-versions NAME [FOLDER]` says what the bucket's earlier versions cost a month at list prices: together, by how long ago
  they were replaced or deleted (oldest first), and the 20 oldest by name (`--limit`). Then it shows the rules for earlier versions the
  bucket has, and what a rule that removes them after `old_version_days` would do: what goes at S3's next daily run, what
  goes in 30 days, and early-delete fees. `--days N` tries another number. It saves nothing; it names the `tw-s3 storage` command that
  shows the plan. `--file KEY` counts one file only; the rule is still for the whole bucket. What such a rule removes is gone for good. It lists every version and opens none (it needs `s3:ListBucketVersions`,
  and `s3:GetLifecycleConfiguration` for the rules; without that one it says so), and stops after a million versions and says so.
- `tw-s3 link NAME KEY [--hours N]` shares one file. Choose 1 to 168 whole hours (7 days).
  A lower `share_link_max_hours` setting also caps the 24-hour default. Anyone with the link can download
  the file while the link works. The tool keeps no copy.
  If your sign-in has two hours left, even a 24-hour link stops within two hours. Signing in again
  does not extend an existing link. Make a new one. With `--json`, `ends` is the requested end and
  `works_until` is the earliest known cutoff. Some sign-ins do not report their end time; the command then
  goes by the longest AWS lets that kind last, and says so:

  | Signed in with | A link lasts at most |
  |---|---|
  | IAM Identity Center (SSO), or a role | 12 hours |
  | Temporary keys of a user (a session token) | 36 hours |
  | A user's permanent access key | 7 days, S3's own limit |

  S3 compares the time stamped on the link with its own clock. If the computer making the link is ahead,
  the link may fail at first. If it is behind, the link may expire early. Sync that computer's clock
  and make a new link.

  A link stops early if the key that signed it is turned off, deleted or revoked, if the sign-in ends, or if access
  to the file is removed; the tool cannot cancel a link once made, and the command says so. For a file encrypted
  with a KMS key, whoever made the link also needs `kms:Decrypt` on that key while the key is on: S3 checks that
  when the link is opened. A link to an archived file whose restored copy has already run out is refused; restore
  the file again first. When a key was turned off or deleted, a KMS key cannot be used or decrypted, or S3 refuses
  the bucket's region, the error says so plainly and that no link was made.
- `tw-s3 rm NAME KEY` deletes with a delete marker only, after the file's name is typed back (`--confirm KEY` with
  `--json`). It is refused where versioning is off or paused, as S3 could then remove the file for good. To do that
  anyway, add `--for-good`: the file's name is still typed back, and the file cannot be brought back. Where versioning
  is on, or your sign-in may not read whether it is, `--for-good` is refused.
  Where versioning is paused, S3 writes the delete marker as the version without an ID (`null`), which takes the place
  of the file's own version without an ID. A file whose every version has an ID of its own loses nothing, so it is
  deleted as where versioning is on, and the command says so; otherwise the refusal and the `--for-good` line name that
  version (the file as it is now, or an older one, with its date and size).
  `tw-s3 restore NAME KEY VERSION` brings an older version back as
  a copy on top; nothing is removed. A version over 5 GB (5,368,709,120 bytes; exactly 5 GB is still one copy) is copied
  inside S3 in parts of 256 MB, larger above about 2.5 TB so there are at most 10,000, and `--json` gives how many in
  `parts` (1 for one copy). Either the whole copy
  becomes the newest version, or the file stays as it was, the parts are cleared and the command says so. It then
  starts from the beginning when run again. A sign-in must last as long as the copy: one that ends cannot clear the parts either. While it runs, the command says
  every 15 seconds or so how much is copied (not with `--json`).
  After each restore an undo line gives the command that brings back what was the newest before, also when the file had
  been deleted, or says that there is no way back (versioning off or paused). It takes one more small request. In
  `--json` the line is in `notes`.
  With the ID of a delete marker, or one that is not there, nothing is changed: the command says which of the two it
  is and gives the command for the newest older version, or says that there is none.
  While versioning is paused S3 keeps only one version without an ID (shown as `null`), and a restored copy takes its
  place. When that version holds bytes the restore is refused, naming it, and nothing is changed: turn versioning on
  first, or download it first (tw-s3 get with `--version null`) and add `--for-good`. A delete marker without an ID is
  replaced without asking, as nothing is lost. `restore --deleted` names each file it left for this reason.
  `tw-s3 files NAME --versions` explains `null` under the listing, and `tw-s3 old-versions NAME` says when versioning is paused
  (changes then add no earlier version) or off.
  What S3 cannot copy this way is refused before anything is changed: an archived version, a file encrypted with a
  key its uploader keeps (SSE-C), and anything in a directory bucket, which keeps no versions.
- `tw-s3 class NAME KEY CLASS` moves one file to another storage class: `STANDARD`, `STANDARD_IA`, `INTELLIGENT_TIERING`,
  `GLACIER_IR`, `GLACIER` or `DEEP_ARCHIVE`. Without `--apply` it only says what that means, in this order: the new class's minimum
  days and early-delete fee, what the class it leaves still charges, what reading costs (for Glacier Flexible Retrieval and Deep Archive:
  that no one can open the file until it is restored, how long that takes and that it costs), the monthly price before and after,
  and the command that undoes it. Amounts are list prices. A file over 5 GB is copied inside S3 in parts: the plan says
  how many and how large, with the exact bytes, and `--json` gives the number in `parts` (1 for one copy).
  S3 changes a class by copying the file onto itself. Where versioning is on, the file as it was stays as an older version, and
  both are charged until a clean-up rule removes it; until then `tw-s3 restore NAME KEY VERSION` brings it back at once, also after a move to
  Glacier. Where versioning is off there is no older version, and the undo line says what to do instead. Where it is
  paused, the preview names the version without an ID the copy would replace, if the file has one. Rules that go by a file's
  age count the copy from the day it was made. An archived file must be restored from the archive first. The copy gets the bucket's own
  encryption and default retention. To move many files by age, use a rule: `tw-s3 storage`.
- `tw-s3 rm NAME FOLDER --folder` deletes every file in a folder, folders inside it too, after the folder's name is typed
  back. It says how many files and how much there is first, and how many are deleted already and stay as they are. S3 takes 1,000 names at a time and answers for each: a file it
  refuses is named with the reason, and the others still go. If S3 gives no clear answer (the connection, Ctrl-C), it
  stops, sends nothing twice, and says which files may or may not be deleted. The exit code is 1 unless every file was
  deleted; the same command again does the rest. It only adds delete markers, so it is refused where versioning is off or
  paused, and `--for-good` does not go with it. It needs version listing, which Read/write and Admin have. To empty a
  whole bucket use `tw-s3 empty`.
- **When your sign-in ends in the middle** of a big `put` or `get`, an `rm --folder`, a `restore` or a `class` change, the
  command stops and says what was done and what was not: the parts S3 has, the bytes kept here, or how many files went or came
  back. It gives the `aws sso login` line with your profile, then the command that carries on, with your options, to copy as it is. Uploads,
  downloads and folders go on where they stopped. One copy of a file over 5 GB starts from the beginning: the file is as it was, but
  the parts already copied stay, and cost storage, until they are cleared (`tw-s3 uploads NAME` lists them).
- Each `rm --folder` writes an **undo note** in the state folder (`deleted-files/`, readable by you only): every file it
  sent and the version it had, written before the files are sent, so a run that was cut or killed has one too.
  `tw-s3 restore NAME --deleted NOTE` brings those files back, each as a copy of that version. A file that is there
  now is left as it is, so the command can be run again after a stop. S3 charges for a copy as for an upload. The notes are
  never removed by the tool; delete one when you no longer need it.

## LocalStack

**Offline tests.** The regular suite runs the CLI against the in-memory sample service.
Linux CI repeats both tests with Moto on Python 3.12. Both runs block outgoing botocore requests.
No account or container is needed.

The tests run only on the pinned versions: boto3 and botocore from `uv.lock`, Moto from
`tests/requirements-moto.txt`. With another version they stop before the first test and name the installed and the
pinned one. The Moto run on your own machine:

```
TW_S3_TEST_MOTO=1 uv run --locked --with-requirements tests/requirements-moto.txt pytest -q tests/test_s3_round_trip.py tests/test_page_api.py tests/test_paging_limits.py tests/test_region_mismatch.py tests/test_dry_run_parity.py tests/test_object_names.py tests/test_slow_aws.py tests/test_large_copy.py tests/test_versioned_objects.py tests/test_encryption_view.py tests/test_bucket_policy_read.py tests/test_bucket_ownership.py tests/test_lifecycle_rules.py tests/test_cors_view.py tests/test_storage_class_view.py tests/test_tags_roundtrip.py tests/test_tag_edges.py tests/test_report_settings.py tests/test_presign_limits.py tests/test_acl_ownership_view.py tests/test_replication_view.py tests/test_access_points_view.py tests/test_notifications_view.py tests/test_intelligent_tiering_view.py tests/test_who_pays_view.py tests/test_multipart_resume.py tests/test_multipart_abort_edges.py tests/test_delete_many.py tests/test_restore_edges.py tests/test_rule_conflicts.py tests/test_key_health.py tests/test_replication_health.py tests/test_cors_risks.py tests/test_range_download_edges.py
```

For optional local development, set `endpoint_url` to a running emulator such as LocalStack.
Every client uses this address (HTTPS, or HTTP on localhost) and each command reports the override.
LocalStack keeps bucket settings but does not enforce them, so it is for tests only.

## Settings (TOML; everything optional)

These are the built-in defaults. Include only the settings you want to override. What each key does,
with an example: the settings reference (docs/settings.md).
For example, set `layouts = { lake = ["landing=30", "curated"] }` to offer the lake layout.
`kms_keys` maps regions to customer-managed key or alias ARNs (excluding `alias/aws/`) and `access_log_buckets` maps regions to bucket names.
An alias is only how the settings name the key: buckets are given the key's own ARN.

```toml
name_pattern = "{scope}-{environment}-{region_short}-{code}"   # the suggested name, like crm-dev-use1-a7f3 (see Bucket names)
regions = ["us-east-1"]           # the first is the default; "*" after it: any commercial region
reserved_names = []
naming_file = ""
environments = ["dev", "qa", "prod"]
sensitivities = ["public", "internal", "confidential", "restricted"]
kms_sensitivities = ["confidential", "restricted"]
kms_keys = {}
access_log_buckets = {}
retention_presets = { short = 30, standard = 365, long = 2555 }
layouts = {}
old_version_days = 7
unfinished_upload_days = 7
managed_by = "tidewater-s3"                    # the ManagedBy tag value: the record
extra_tags = {}
required_tags = ["Owner"]                      # used only without the shared tag rules file (see Tags of your own)
tag_suggestions = []                           # quick picks, likewise
tag_rules_file = ""                            # the shared tag rules; empty: TIDEWATER_TAGS_FILE, else ~/.config/tidewater/tags/tags.toml
# The service and the nightly check
plugin_id = "buckets"                          # its id in the console
menu_label = "Amazon S3"                       # its own menu entry in the console
serve_host = "127.0.0.1"
serve_port = 21101
serve_url = ""                                 # how the console reaches it; default http://host:port
token_file = "~/.config/tidewater-console/tokens/buckets.token"   # inside the console's folder, so a console in a container can read it
state_dir = "~/.local/state/tidewater-buckets"
check_time = "02:30"
stale_check_hours = 36
home_lead = true                               # ask to lead the console's Home with the Overview
# AWS access and what `tw-s3 setup` makes
account_id = ""                                # the account these settings are for; another sign-in is refused
role_arn = ""                                  # the narrow role; empty: your own sign-in as it is
endpoint_url = ""                              # tests only: LocalStack's address instead of AWS; empty: AWS
role_name = "tidewater-buckets"
role_trusted = []                              # who may switch to the role. Empty: only the computer Tidewater runs on, when it has its own sign-in. If it has none, setup stops and asks for a name.
kms_alias = "alias/tidewater-buckets"
log_bucket_pattern = "s3-access-logs-{account}-{region}"
log_retention_days = 365
# The free console (`tw-s3 install`)
console_url = ""                               # empty: TIDEWATER_CONSOLE_URL, else http://127.0.0.1:21090
aws_console_domain = "console.aws.amazon.com"  # the bucket page's Open in AWS console link
console_start = ["tidewater-console", "start"] # the console's own command, run when none answers
# The owner picker (New bucket and Change forms): slug -> display name
owner_people = {}
owner_groups = {}
owners_from_buckets = true                     # also offer the owners already on managed buckets
owner_directory = ""                           # "identity-center": also offer Identity Center's users and groups
group_grants = false                           # true: Add access for a group is one grant for the group (see Groups)
group_roles = {}
identity_store_id = ""                         # d-...; empty: the account's own Identity Center
identity_center_region = ""                    # empty: the first region
directory_refresh_hours = 24                   # how long the kept list is used before it is read again

# New bucket form and retention
default_environment = ""
default_sensitivity = ""
default_retention = ""                         # empty: never (kept until you delete them)
never_delete = true                            # false: every bucket must say when its files are deleted
default_storage = "smart"
min_retention_days = 1
max_retention_days = 3650
kms_everywhere = false
account_regional_names = false
transition_presets = { ia = "STANDARD_IA:30", instant = "GLACIER_IR:60", archive = "GLACIER:90", deep = "DEEP_ARCHIVE:180" }
tiering_archive_days = 90
tiering_deep_days = 180

# Accounts, events and web apps
org_accounts = {}
org_accounts_from = "settings"
org_role_arn = ""
org_refresh_hours = 24
org_role_name = "tidewater-buckets-org-read"
org_trusted = []
grant_accounts = []
event_accounts = []
cors_any_origin = false
cors_max_age_seconds = 3600
access_point_pattern = "{project}-{environment}-{point}"
runner_user_name = "tidewater-s3-runner"
sample = false

# Replication and backups
replication_role_name = "tidewater-s3-replication"
replication_role_arn = ""
replication_accounts = []
replication_transfer_cents_per_gb = 2
backup_role_name = "tidewater-buckets-backup"
backup_role_arn = ""
backup_vault = "tidewater-buckets"
backup_cents_per_gb_month = 5

# Reports, costs and size alerts
inventory_prefix = "inventory"
storage_lens_prefix = "storage-lens"
storage_lens_report = true
access_log_reads = true
forgotten_after_days = 90
exposure_weights = { public_blocked = 40, own_account = 25, tls_only = 20, encrypted = 15 }
stats_refresh_hours = 24
request_metrics_offer = true
request_metrics_cents_per_month = 480
monthly_budget_dollars = 0
cost_tags = ["Owner", "Project"]
tip_min_saving_cents = 100
tip_growth_percent = 20
size_limit_gb = 0
size_limits = {}
size_warn_percent = 90

# Network-only access for new buckets by sensitivity (see Network-only access)
network_default = {}

# GuardDuty upload scanning
scan_buckets = []
scan_cents_per_gb = 9
scan_deny_threats = false

# Files on your own sign-in (the files commands)
share_link_max_hours = 168

# S3 Express One Zone directory buckets: the plan's cost note
express_cents_per_hundred_gb = 1100

# Table buckets (tw-s3 tables; see Table buckets (S3 Tables))
tables_unreferenced_days = 3
tables_noncurrent_days = 10
tables_storage_class = "standard"
tables_cents_per_hundred_gb_month = 265
```

## Licence

Free to use, with the source code open to read and change, under the Functional Source License (FSL-1.1-ALv2). The one limit: you
may not offer it, or something much like it, to others as a competing commercial product or service. Two years after its release,
each version also becomes available under the Apache License 2.0.

The full texts are in LICENSE and NOTICE. Changes: CHANGELOG.md.

## Access card: who can reach a bucket, add and remove access

Each bucket page has an **Access** button (next to How to access). It opens a card with:

- **Who can reach it**: the grants made here (people from IAM Identity Center by name, roles), every other
  bucket-policy statement, grants in the bucket's ACL, and IAM Access Analyzer findings (when the role may read them), with whether public access
  is blocked.
- **Add access**: Who is a search by name: Identity Center's groups and people first (the Owner list, setting
  `owner_directory = "identity-center"`), then the account's IAM roles, then its single IAM users (AWS's own service
  roles and the tool's role are left out). When the tool may not list roles and users, pick a person or a group or
  type a user name or a role ARN in this account, as before. A pick is checked like a typed value. Then a level:
  - **Read**: open and download files (and see their names).
  - **Write**: add, change and delete files, not open them. People and groups still see the file names; roles and
    single users do not.
  - **Read/write**: open, add, change and delete files. A changed or deleted file keeps its earlier version for as long as
    the bucket's clean-up rule says; the plan gives the number of days, or says a delete is final where versioning is not on. No
    level can delete a version directly; an Admin can change the rules that clean up earlier versions.
  - **Admin**: Read/write, plus read every bucket setting and change its lifecycle, CORS, event notifications, inventory, archive
    tiers and request metrics. Never the policy, tags, encryption, versioning, object lock, public access block,
    replication or logging, and never deleting the bucket. An Admin can open earlier versions, cannot delete one directly, and
    can change the clean-up rules (the lifecycle) that remove them. Always the whole bucket.
  - **Folder** (optional, not for Admin): access and listing only under that folder.
  - **If they already have access there**, at another level on the same folder: **Replace it** (picked at the start) or **Keep
    both**. The plan says what goes, what stays and what that still allows.
- **Remove** on each grant.

When someone leaves, remove their access to your buckets. A new person with the same sign-in name would get it.

Every change is a plan first (plain words, then the exact calls under Details); nothing changes until it is
confirmed, and apply checks the bucket again. A new level for the same grantee and folder replaces the old one, unless you pick Keep both. A
group gives each of its people today their own grant (people who join later are not included) unless the setting
`group_grants = true` (Settings > S3 > Groups, "A group stays one grant"; off by default) is on: then the
**group stays one grant** and the card lists it as the group (`Data engineers · Read`): people who join it later get
access, people who leave lose it (see "Groups" below).

How a person is named in a bucket policy: Identity Center users cannot be named directly, so each grant is a
statement for this account's Identity Center roles (`role/aws-reserved/sso.amazonaws.com/`, which only Identity
Center can make or assume) whose session name is the person's user name (Identity Center sets it at sign-in):

```json
{"Sid": "TwGrant…", "Effect": "Allow", "Principal": {"AWS": "*"}, "Action": ["s3:GetObject"],
 "Resource": "arn:aws:s3:::BUCKET/*",
 "Condition": {"StringEquals": {"aws:PrincipalAccount": "ACCOUNT"},
               "ArnLike": {"aws:PrincipalArn": "arn:aws:iam::ACCOUNT:role/aws-reserved/sso.amazonaws.com/*"},
               "StringLike": {"aws:userid": "*:USER_NAME"}}}
```

So the person has it whichever permission set they sign in with (a permission set that denies S3 still wins). The
account is fixed, so Block Public Access sees the policy as not public and stays on; other accounts and "anyone" are
refused. The grant is recorded in a `TwGrant` tag (`person:ACCOUNT:USER_NAME LEVEL FOLDER`) like the grants
below, and the nightly check repairs a statement that goes missing. From the command line: `tw-s3 grant NAME
user:USER_NAME read` (or `write`, `read-write`, `admin`).

**Buckets with a KMS key of their own.** A KMS grant must name one IAM principal, and a person is not one, so each
person instead gets one statement in the key's policy with the same conditions, usable only through S3 in the
bucket's region and only for that bucket's data (its encryption context):

```json
{"Sid": "TwS3-BUCKET-TwGrant…", "Effect": "Allow", "Principal": {"AWS": "*"},
 "Action": ["kms:Decrypt", "kms:GenerateDataKey"], "Resource": "*",
 "Condition": {"StringEquals": {"aws:PrincipalAccount": "ACCOUNT", "kms:ViaService": "s3.REGION.amazonaws.com"},
               "ArnLike": {"aws:PrincipalArn": "arn:aws:iam::ACCOUNT:role/aws-reserved/sso.amazonaws.com/*"},
               "StringLike": {"aws:userid": "*:USER_NAME",
                              "kms:EncryptionContext:aws:s3:arn": ["arn:aws:s3:::BUCKET", "arn:aws:s3:::BUCKET/*"]}}}
```

Read gets `kms:Decrypt`; Read/write, Write and Admin also `kms:GenerateDataKey`. The plan shows the
`PutKeyPolicy` call and says so in plain words; Remove takes the statement out. Every other statement in the key's
policy (the account's own, other buckets', hand-written ones) is kept as it is, the key's policy must stay under
32 KiB, and the lockout safety check is never switched off. The key's policy is read again at apply, so a change to
it after the plan (by another bucket's grant, say) refuses the plan. The nightly check reports a missing or
changed statement as "Key policy" (no repair plan: Add access again for the same person puts it back). Roles typed
as ARNs still get a KMS grant, as before. A KMS grant this tool made for a role, user or account that has no recorded access
any more is reported as "Old key permission"; Remove (or `tw-s3 revoke`, at any level) takes it away. A KMS
grant made by anyone else is never touched. The role needs `kms:GetKeyPolicy` and `kms:PutKeyPolicy` on the
configured keys (`tw-s3 setup` adds them, and a Deny on switching the lockout check off).

**Groups** (setting `group_grants = true`; off by default, a group is its people one by one, and group grants
made earlier are still listed and removable). A policy cannot name an Identity Center group either, so each group is
mapped to the **sign-in role** its people use in this account, in **Settings > S3 > Groups** (setting
`group_roles`, group slug from the Owner list -> IAM role name). The page offers one field per group, with this
account's sign-in roles to pick from: roles read with `iam:ListRoles` whose trust lets people sign in (Identity
Center's `AWSReservedSSO_` roles, shown by their permission set's name, first; then roles that trust a SAML or
OpenID Connect provider; service roles and the tool's own role are left out). The list is kept in the state folder
and read again after `directory_refresh_hours` (`tw-s3 owners --refresh` reads it at once). With no list yet, a
role name can be typed. A group's grant names its role, in the bucket policy and (on a bucket with its own key) the
key's policy alike, at any path:

```json
"Condition": {"StringEquals": {"aws:PrincipalAccount": "ACCOUNT"},
              "ArnLike": {"aws:PrincipalArn": ["arn:aws:iam::ACCOUNT:role/ROLE_NAME",
                                               "arn:aws:iam::ACCOUNT:role/*/ROLE_NAME"]}}
```

No user name is in it, so joining or leaving the group changes nothing on the bucket. **A group with no role cannot
be picked**: Add access leaves it out of Who and its line says which groups are not offered and why ("Not offered:
Finance (no sign-in role yet; pick one in Settings > S3 > Groups)"); the Settings page's Groups line names them too;
a plan for one is refused in the same words. Two groups may not share a role (the policy could not tell them apart;
the save is refused), and a role no longer in the account's list is refused. The mapping is the admin's word that
the role is the group's: anyone else who signs in with that role gets the same access. The grant is recorded as
`group:ACCOUNT:GROUP_ID:role:ROLE_NAME LEVEL FOLDER`; older grants (`group:ACCOUNT:GROUP_ID:PERMISSION_SET[/...]`,
the roles of the group's permission sets) are still listed, checked and removable. People in the group who had their
own grant at the same level and folder lose that grant in the same plan (the group's covers it); another level stays
and the plan says so. Changing a group's role later does not change its grants already made (Add access again).

Reading a group's people needs `identitystore:ListGroupMemberships`, and the role list `iam:ListRoles` (statement
`ListRolesAndUsers`), both read only, on the tool's role (`tw-s3 setup` always adds `ListRolesAndUsers`, the names of
the account's roles and users; the group reads come with the Owner list). The Identity Center permission-set reads of the earlier group grants
(`ReadGroupSignIn`) are no longer asked for.

## Access grants

Give a role, a user or another account object access to a managed bucket, or to one folder of it,
and take it away again. On Linux, from the project folder:

```bash
tw-s3 grant example-bucket arn:aws:iam::111122223333:role/reports read --folder data/in
```

Or **Grant access** on the bucket page. Modes: `read`, `write`, `read-write`, `admin` (and `replicate`, see
Replication). `revoke` takes the same bucket, principal and mode and refuses a grant that is not there. Both are a
dry run until `--apply` (or the console's confirm). Refused before anything changes: a wildcard or
pattern as the principal, a folder with `..`, `*`, `?` or a variable in it, and another account
that is not listed in the setting `grant_accounts`. How grants are kept, checked and repaired is under
Commands (**grant** and **revoke**); `tw-s3 who` lists them (see Who can reach it).

## Storage class transitions

On a managed bucket, open Change and enter one rule per line in Storage transitions.
The CLI change option is `--transition`, repeated once per rule. Use a preset or
`CLASS:DAYS` for the bucket, or prefix it with a folder as in `raw/logs=GLACIER:120`.
Use one destination per scope. Folder scopes must be disjoint. Leave the list empty
to keep existing rules. A supplied list replaces all transitions. Use `off` to clear them.

The default settings are editable in TOML. Changing a preset leaves existing buckets alone.

```toml
[transition_presets]
ia = "STANDARD_IA:30"
instant = "GLACIER_IR:60"
archive = "GLACIER:90"
deep = "DEEP_ARCHIVE:180"
```

Choose a positive age before expiry, at least 30 days for Standard IA.
Review the plan and type the bucket name to apply a lifecycle configuration
containing transitions. S3 moves eligible current versions, including existing
objects old enough to qualify. Removing the rule leaves moved objects in place.
Glacier Flexible Retrieval and Deep Archive require a restore before reading.

### The Storage card (and new buckets on Intelligent-Tiering)

Each bucket page links **Storage**, a pop-up card: the storage class moves for the whole bucket and each folder,
how long earlier versions are kept, when unfinished multipart uploads are cleared, the bucket's Standard GB from the
Overview, the saving each move could bring (a ceiling, plus the one-time move fee per 1,000 objects) and its
**catches**: objects under 128 KB stay in Standard; minimum days a class is billed (Standard-IA 30, Glacier
Instant and Flexible 90, Deep Archive 180) against the next step, the expiry and the old-version days; what
reading costs or whether a restore is needed; Intelligent-Tiering's monitoring fee; object lock keeping versions
longer. **Change storage** takes:

- Where: the whole bucket or one of its folders (the other scopes stay as they are). A folder has moves of its own
  only when the whole bucket has none: S3 would apply both.
- Storage class: Intelligent-Tiering from day 0 (`smart`, always offered), a preset, Standard only (no moves), or
  custom steps `CLASS:DAYS` joined by `+`, like `STANDARD_IA:30+GLACIER:180` (colder each step; 30 days in
  Standard-IA before the next step; the last step before expiry).
- Keep earlier versions for / Clear unfinished uploads after: days for this bucket (tags `TwOldVersionDays`,
  `TwUploadDays`); empty keeps them, 0 goes back to the settings' `old_version_days` / `unfinished_upload_days`.
  Versioning stays on.

The card and `tw-s3 storage NAME` also list every lifecycle rule S3 has for the bucket now, in words: which files it covers
(a folder, the start of a name, tags, sizes) and what it does (moves, expiry by days or from a date, earlier versions,
unfinished uploads). A rule that is switched off says so, and one made, changed or removed by hand is marked. A plan
that changes or removes a rule says what it did and what it will do.

Rules that are at odds are named too. Moves for overlapping folders, or after the files expire, are refused before anything is saved,
with both rules and the fix in the words. Two rules made by hand that contradict each other (a folder kept longer than the
bucket keeps anything, a move that never happens) show as **Conflict** lines on the card, with what S3 does about them.

Moves to Standard-IA or Glacier, and keeping earlier versions or unfinished uploads for fewer days, need the bucket name typed back;
Intelligent-Tiering (no read fee, no restore), taking moves off, and keeping files or earlier versions longer do not.
**Use Intelligent-Tiering** on the card is the one-click plan.

New buckets start on Intelligent-Tiering (setting `default_storage = "smart"`; the New bucket form's Storage tiering
field, `tw-s3 new --storage standard|smart|PRESET|CLASS:DAYS`). Buckets made before keep what they have.

```
tw-s3 storage NAME                                     # the card
tw-s3 storage NAME smart                               # Intelligent-Tiering from day 0 (dry run)
tw-s3 storage NAME STANDARD_IA:30+GLACIER:180 --folder raw --apply --confirm NAME
tw-s3 storage NAME --old-version-days 30 --upload-days 3 --apply --confirm NAME
tw-s3 change NAME --old-version-days 0                 # back to the settings' default
```

**The next 30 days.** A plan that saves lifecycle rules also says what they move or expire in the next 30 days and what that
costs and saves. The numbers are upper limits, from the bucket's daily sizes the tool already keeps: a file old enough to act
by then was in the bucket on every day since that age, so the smallest size since is the most it can be. Where files are
often replaced or the folder is small the real numbers are lower. To count them, add `--count-files` to `tw-s3 storage` or
`tw-s3 change`:

```
tw-s3 storage NAME STANDARD_IA:30 --count-files         # counts, changes nothing
```

**Earlier versions that go for good.** A rule for earlier versions also acts on those in the bucket already, however old. So any plan
that starts to remove them, or removes them sooner than the bucket's own rules do, says EARLIER VERSIONS ARE REMOVED FOR GOOD, what
happens to them now, and the command that shows them first, like `tw-s3 old-versions NAME --days N`. That includes adopting a bucket and a repair.

`--count-files` lists every file version on your own sign-in (it needs `s3:ListBucketVersions`; files are not opened) and says how many
files and earlier versions move, expire or are removed for good, the fees paid once, what storage costs a month afterwards, and
what the rules the bucket has now would do in the same days. Earlier versions come with dates: how many go at S3's next daily run,
because they are old enough already, and from which day to which the rest go. Delete markers that go are counted too; no
deleted file comes back when its marker goes. It stops after a million versions and says so; that many cost
about half a cent in requests. Files added later and unfinished uploads are not counted.

Savings use Overview storage rates and the last cached Standard volume. For example,
100 eligible GB moved to Standard IA saves about $1.05 per month in storage alone.
The bucket estimate is an upper bound against Standard for that reading. Overview
cannot measure eligible ages, versions or folder sizes. Without a reading the plan
shows the rate per eligible GB. Requests, minimum storage periods, small objects,
archive overhead and retrieval charges can outweigh the saving.

## Event notifications

On a managed bucket, choose **Set event notifications**. Select created or removed,
enter an optional folder such as `incoming/reports`, and supply the destination
ARN. An empty folder covers the bucket. For a CLI preview on Linux from the
project folder, set TARGET_ARN to the destination ARN first.

```bash
tw-s3 notify example-bucket created "$TARGET_ARN" --folder incoming --plan-file events.json
```

Review the complete configuration and notes. Apply requires the bucket name
typed back because delivered messages cannot be recalled. The tool rechecks
the destination and current configuration, writes once and reads it back.
Avoid concurrent edits during apply. S3 replaces the whole configuration.

- Use a standard SQS queue, standard SNS topic or unqualified Lambda function
  in the bucket region. Other accounts require an explicit entry in the
  private `event_accounts` list and permission to check the destination.
  The destination must already permit delivery from S3. S3 validates this
  on write and may send test messages. Avoid overlapping prefixes for the
  same event and functions that write back to their own input folder.
- For EventBridge, supply an existing enabled rule ARN on the same account's
  default regional bus. **All bucket events reach that bus** and other rules
  can run. The tool checks the rule pattern and leaves downstream targets
  to the rule owner. Use this exact pattern for the example above. For
  removed events use `Object Deleted`. Omit `object` for the whole bucket.

```json
{
  "source": ["aws.s3"],
  "detail-type": ["Object Created"],
  "detail": {
    "bucket": {"name": ["example-bucket"]},
    "object": {"key": [{"prefix": "incoming/"}]}
  }
}
```

**Do the targets still exist?** The bucket page's Event notifications line says what is sent where and for which files,
also for notifications made by hand, and marks a queue, topic or function that was deleted since with TARGET GONE. Its
messages are lost, and S3 refuses any other change to the bucket's notifications until the target is made again under the
same name or that notification is taken out in the S3 console; a plan says so before you apply it. A target in another
account, or one the tool may not read, is listed as not checked. Not checked at all: whether a target's own policy lets S3
send to it, a function's version or alias, and which EventBridge rules pick up the events.

Preview role setup before rollout. It adds S3 notification reads and writes,
plus GetQueueUrl, GetTopicAttributes, GetFunctionConcurrency and DescribeRule.
Delivery and downstream processing can incur charges.

## CORS for web apps

A web app in a browser can reach a bucket only when the bucket's CORS rules name its website. On a
managed bucket choose **Set browser access (CORS)**, or preview on Linux from the project folder:

```bash
tw-s3 cors example-bucket read-upload https://app.example.com --plan-file cors.json
```

The tool keeps one rule per bucket (ID `tw-s3-cors`), in fixed shapes only:

- `read` (GET, HEAD), `upload` (PUT) or `read-upload` (GET, PUT, HEAD); never POST or DELETE.
- Websites named one by one as `https://host` or `https://host:port` (up to 20); `http://` only for
  `localhost` and `127.0.0.1`. No paths and no wildcards. `*` (any website) only when the setting
  `cors_any_origin = true` allows it, and then the bucket name must be typed back.
- Fixed headers (Authorization, Content-Type, Content-MD5, `x-amz-*`), ETag exposed for multipart
  uploads; browsers keep the answer for `cors_max_age_seconds` (3600 by default).

CORS never makes the bucket public: every request still needs a signature the bucket's own access
rules accept (the person's sign-in, or a presigned link). The plan replaces the bucket's whole CORS
configuration; rules made by hand are listed in the plan and need the bucket name typed back.
The bucket page says in words what a wildcard in a rule lets in: `https://*.example.com` is any website under
example.com, but `https://app.example.com*` is any website, as `https://app.example.com.other.example` fits it too.

A rule made by hand that is too wide gets a line of its own on the bucket page, **CORS too wide**, and a `CORS:` line under
the bucket in `tw-s3 check`:

- **Any website with sign-in details**: a wildcard such as `https://*`, which S3 answers with the website's own address and
  leave to send credentials, or `*` with the Authorization header allowed.
- **Any website with PUT, POST or DELETE**, the methods that change files.
- **POST or DELETE from a named website**: this tool never allows them, so leave out what the web app does not use.

CORS is not part of the recipe, so these lines are no differences: the bucket's status and the check's exit code stay the
same. The tool's own rule for any website is not called too wide while `cors_any_origin` is on.

The CORS line and the check also say plainly when a rule read back names a method S3 does not take (only GET, PUT, HEAD,
POST and DELETE are), or an empty header or one with more than one `*`; an empty origin reads "no website". The sample's
stand-in AWS keeps rules as S3 does: at most 100 rules, one `*` in an origin or header, an ID of at most 255 characters,
a max age of 0 or more, and methods from S3's five. Rules the tool writes stay inside those limits.

To only read a bucket's CORS rules, leave the choice out:

```bash
tw-s3 cors example-bucket
```

It lists every rule whole (its methods, each website, the headers and how long browsers keep the answer), says what a
wildcard lets in and what is too wide, and plans nothing. `--json` gives the rules as S3 holds them.

`off` removes CORS. Apply makes the plan again from what is there, refuses if it changed, then
reads the rule back. Setup gives the tool's role `s3:GetBucketCORS` and `s3:PutBucketCORS`.

## S3 Access Points

An access point is a second address for a bucket with its own policy: one per team or folder, so a
team's apps use their own point and a mistake in one point's policy never touches another's. On a
managed bucket, preview on Linux from the project folder:

```bash
tw-s3 access-point example-bucket add finance --folder reports/ --plan-file ap.json
```

- `add AP`: a point limited to one folder (or the whole bucket), `--mode read` (the default) or
  `read-write`, and with `--vpc vpc-...` reachable only from that VPC (S3 fixes a point's network when it
  is made). Its name comes from the setting `access_point_pattern` (`{project}-{environment}-{point}` by
  default, so `finance` on the bucket of project `crm` in `prod` is `crm-prod-finance`; for a personal bucket the
  owner stands in place of the project, and without a project or environment the name is `{owner}-{point}`). S3 allows
  3 to 50 lower case letters, digits and hyphens. Points made earlier keep their names. Every Block Public Access switch is on for the point, and S3 never lets them be
  turned off later.
- The point's policy is made from its record only: TLS only, nothing outside its folder, no writes
  on a read point, and one statement per grant. Its record is the point's own tags (`ManagedBy`,
  `TwBucket`, `TwFolder`, `TwMode`, `TwVpc`, one `TwGrant...` per grant).
- The first point adds one statement to the bucket's policy, AWS's recommended pattern: object reads,
  writes and listing only through access points of this account (`s3:DataAccessPointAccount`), and the
  tag `TwAccessPoints=on` so every later plan keeps it. Removing the last point takes both away.
  No one gets anything through a point until they are granted it.
- `tw-s3 grant NAME WHO MODE --access-point AP` (and `revoke`): the same people, groups, roles and
  accounts as a bucket grant, at most the point's mode, on the point's folder. On a bucket with its own
  KMS key, grant on the bucket itself (that grant also covers the key).
- `remove AP` deletes a point the tool made (the bucket name typed back); objects are not touched.
- `list` shows each point with its folder, mode, network and grants; points made by hand are listed
  only, never changed, with each statement of their policy in words. Multi-Region Access Points that include
  the bucket are listed read-only. Points other AWS accounts made on the bucket are not listed: S3 shows them
  only to their owner.
- Network origin: `any network` (S3 calls it Internet) means S3 does not look at where a request comes from; it
  does not make a point public. `only from VPC vpc-...` means requests must come through that VPC's S3 endpoint;
  the bucket's own address is not limited by it. A network rule on the bucket (`tw-s3 network`) counts for its
  points too, and the list says when the two leave no one a way through.
- A point whose policy lets anyone in is called open to anyone, unless the point's, the bucket's or the account's
  Block Public Access stops it. On a VPC-only point it is called open to anyone in its VPC: S3 never counts such a point as
  public, so Block Public Access does not stop it there.
- The nightly check reports points made or changed by hand (policy, network, Block Public Access or
  record) as differences of the bucket. Its repair plan never changes a point.
- Console: the bucket page's **Access points** card lists them and opens the form; the Access card shows
  the people and groups granted on each point, and each point made by hand (also on a bucket with none of the
  tool's own). Sample mode shows a made-up point.
- Setup gives the tool's role the access point calls (`s3:CreateAccessPoint`, `s3:DeleteAccessPoint`,
  `s3:GetAccessPoint`, `s3:GetAccessPointPolicy`, `s3:PutAccessPointPolicy`, `s3:TagResource`,
  `s3:UntagResource`, `s3:ListTagsForResource` on access points, and `s3:ListAccessPoints`,
  `s3:ListMultiRegionAccessPoints`); it still never reads, writes or deletes objects.

## Malware scanning of uploads

List the exact bucket names in `scan_buckets` before previewing setup. Setup plans a separate
GuardDuty role that can read and tag objects throughout those buckets, enable EventBridge
delivery and write a validation object. The tool role can pass that role only to GuardDuty.
Review setup separately before enabling scans. A network-only rule blocks the scanner.

Plan with `tw-s3 scan NAME on` for all new uploads or add `--folder incoming` for the
`incoming/` prefix. Repeat to change scope. The console offers Malware scanning on the
bucket page. Both paths require the bucket name to confirm changes. Existing objects
are outside the scan. Budget an illustrative $0.09 per GB plus object, request and tag
charges. Verify regional pricing before use.

GuardDuty writes `GuardDutyMalwareScanStatus`. Set `scan_deny_threats` and plan on again
to deny reads of versions tagged `THREATS_FOUND` anywhere in the bucket. Pending scans,
untagged objects and skipped scans can still be read. Anyone able to change object tags
can affect enforcement. This rule does not invalidate cached copies. While it is in a bucket's
policy, only an admin changes that bucket's scanning in the console. `tw-s3 scan` has no such
roles: whoever can run it with the tool's AWS sign-in can change it.

The check compares recorded scope and tagging with active protection. Overview shows
completed and infected scan counts for the preceding day at the last check. Missing
metrics show as unavailable. Plan `tw-s3 scan NAME off` to remove protection and its
managed deny before deleting a bucket. Existing object tags and the setup role remain.

## Network-only access

A bucket that should be reached only from inside your own network (an office VPN, the VPC your apps run
in): only requests through the named VPC endpoints, or VPCs, get in; everything else is refused. On a
managed bucket, preview on Linux from the project folder:

```bash
tw-s3 network example-bucket only --vpce vpce-0a1b2c3d4e5f60718 --plan-file net.json
```

- `only --vpce ID[,ID]` (VPC endpoint ids, `aws:SourceVpce`) or `only --vpc ID[,ID]` (VPC ids,
  `aws:SourceVpc`; S3 sees a VPC only through an S3 endpoint in it), at most 10. The bucket policy gains one
  Deny statement (`TwNetworkOnly`) and the rule is recorded in the tag `TwNetwork`, so every later plan
  (grants, access points, change, repair) keeps it. Applying needs the bucket name typed back: it cuts
  everyone else off.
- **Never refused**, so the rule can never lock the tool out and `tw-s3 network NAME any` can always undo
  it: the tool's own role, the backup role and the replication role (their ARN from the settings, else
  their name in this account), and AWS services acting as themselves (access-log delivery, inventory).
- **What stops working from outside that network**, said in every plan: downloads and uploads in the AWS
  console, `tw-s3 files`, `get`, `put` and `link` on a person's own sign-in, share links opened from home
  or a phone, apps outside it, and people at home unless their connection comes in through it.
- `any` takes the rule off (policy first, then the record). `tw-s3 network NAME` shows the rule.
- New buckets: the setting `network_default` gives buckets of a sensitivity a rule when they are made,
  like `network_default = { restricted = "vpce:vpce-0a1b2c3d4e5f60718" }` (off by default). Buckets
  already made keep what they have.
- The nightly check reports the statement removed or changed by hand, or the tag changed by hand, and its
  repair plan puts the rule back. `tw-s3 who` and the Access card list the rule (a Deny, never public).
- Console: the bucket page shows a **Network** fact and a **Set network-only access** form. Sample mode's
  ledgers bucket is reachable only from a made-up endpoint.
- No new permission: the tool's role already writes the bucket's policy and tags. Guardrails are
  unchanged (a Deny statement never makes a bucket public).

## Table buckets (S3 Tables)

### What a table bucket is, and when to use one

A **table bucket** is a kind of S3 bucket made for tables, not files. It holds **Apache Iceberg** tables:
data laid out in rows and columns that query engines such as **Amazon Athena**, **Amazon Redshift** and
**Amazon EMR** (Spark) read and write with SQL. S3 manages the table's files for you: it merges small
files into bigger ones (compaction), drops old snapshots and removes files no table refers to any more.
Tables are grouped in **namespaces** (like databases). Athena and Redshift find them through the AWS Glue
Data Catalog once the **analytics integration** is on in that region.

| Use a table bucket when | Use a normal bucket when |
|---|---|
| the data is a table you query with SQL (sales, events, logs as rows) | the data is files: documents, images, backups, exports, web pages |
| many jobs add or change rows over time and you want up-to-date queries | files are written once and read whole |
| you want S3 to keep the table fast and tidy without your own clean-up jobs | you need folders, share links, replication or backups from this tool |
| Athena, Redshift, EMR or another Iceberg engine is how people read it | people or apps fetch the files themselves |

A table bucket is not a place for loose files, and the tool's file commands, share links,
replication and backups work on normal buckets only. Not sure? Start with a normal bucket; move a dataset
to a table bucket when it has become a table that people query.

### Commands and console

Apache Iceberg tables kept by S3 (for Athena, Spark, EMR or Redshift) live in **table buckets**, not
ordinary buckets. The tool makes and manages table buckets; it **never reads or writes table data**
(tables are made by your engine). Preview on Linux from the project folder:

```bash
tw-s3 tables new sales-lake --owner sales --environment prod --sensitivity internal --namespace orders --plan-file lake.json
```

- `tables new NAME`: encryption (S3-managed, or the region's KMS key for the sensitivities in
  `kms_sensitivities`; the key's policy then gains one statement, `TwS3TablesMaintenance`, letting S3
  Tables maintenance use it for this account's table buckets in that region only), the storage class of
  new tables (`--storage standard|intelligent-tiering`, setting `tables_storage_class`), **unreferenced
  file removal** (files no table refers to are marked noncurrent after `--unreferenced-days` and deleted
  `--noncurrent-days` later; `--no-file-removal` turns it off), `--namespace NS` (repeatable) and the
  tool's tags (`ManagedBy`, `Owner`, `Environment`, `DataSensitivity`, and `TwFileRemoval`, the record of
  the file removal setting). Names: 3 to 63 lower case letters, digits and hyphens. With `--project P` you can leave
  `NAME` out: the name then follows the same naming rule as new buckets (Settings, Naming), and the tags `Project` and
  `Scope` are set. `--tag KEY=VALUE` adds a tag of your own; the list and the required tags are those of `tw-s3 new`.
- `tables namespace NAME add NS [NS ...]`: namespaces (Iceberg databases) in a table bucket the tool made.
- `tables maintenance NAME on|off [--unreferenced-days N] [--noncurrent-days N]`: file removal.
  **Compaction and snapshot expiry** are per-table settings that S3 turns on for every new table; the
  bucket page shows them, the tool does not change them.
- `tables analytics on|off [--region R]`: the **AWS analytics services integration** in a region, the
  Glue Data Catalog's federated catalog `s3tablescatalog` over every table bucket of the account in that
  region, in IAM access mode (who may query a table is decided by IAM, not Lake Formation grants). It
  reaches beyond one bucket, so the plan says so; it asks for no typed name, on or off. `tables new
  --analytics` turns it on with the new bucket. Off removes only a catalog this tool made. Lake Formation
  permissions given on it go with it: after turning it on again they have to be given again.
- `tables delete NAME`: an empty table bucket only (no tables; its empty namespaces go first), with the
  name typed back.
- `tables list` and `tables show NAME` read only: every table bucket in the regions in service (made by
  the tool, or by hand and listed only), and one bucket's settings, namespaces, table count (names only)
  and anything that differs from its record (tags, KMS for its sensitivity, file removal). When the bucket's own
  KMS key is turned off, being deleted, gone, in another region or another AWS account's, a **KMS key** line says so
  with what to do (one read, `kms:DescribeKey`); on a bucket the tool made it also counts as a difference.

Console: the S3 section's **Tables** tab lists table buckets (search, filters, 100 a page) with New
table bucket and the analytics integration per region; a page per table bucket has Add namespaces,
Change file removal and Delete (empty only). Sample mode shows a made-up table bucket with four made-up tables
and one made by hand. Cost (in the plan): table storage at `tables_cents_per_hundred_gb_month` (265:
$0.0265/GB a month) plus requests and maintenance; an empty table bucket costs nothing.

Setup gives the tool's role the S3 Tables calls on table buckets and namespaces and the one Glue
catalog, and denies table data, tables and table policies outright (an IAM change: run `tw-s3 setup` again to see
it as a plan; nothing changes until you add `--apply`).

## Replication

S3 can copy every new object of a managed bucket to another managed bucket, in the same region or
another one. On a managed bucket choose **Set replication**, or preview on Linux from the project folder:

```bash
tw-s3 replicate example-bucket example-copy --storage-class STANDARD_IA --plan-file rep.json
```

First, once per account, `tw-s3 setup --replication --apply` makes the role S3 copies with
(`tidewater-s3-replication`, setting `replication_role_name`); put the ARN it prints in
`replication_role_arn`. Run `tw-s3 setup` again too: the tool's role gains
`s3:GetReplicationConfiguration`, `s3:PutReplicationConfiguration`, `s3:CreateJob`,
`s3:ListJobs`, `s3:DescribeJob` (to say how a one-time copy is going),
the right to pass the replication role to S3 only, and `iam:GetRole` on that one role (to see that it is there).

- One rule per bucket (ID `tw-s3-replication`), for the whole bucket or one folder (`--folder`),
  to a bucket this tool manages, with versioning on. Copies can use another storage class.
- Deletes are not copied unless `--deletes` (delete markers then hide the object in the copy
  too). Copies are never deleted by the tool.
- A bucket with a KMS key copies only to a bucket with a KMS key; the copies use the
  destination's key.
- `--existing` also copies what is already there, once: the plan starts one S3 Batch
  Replication job (S3 runs it; $0.25 a job plus $1 per million objects, shown in the plan from the
  Overview's object count). `tw-s3 copy-jobs NAME`, the bucket page's **One-time copy** line and the S3 console (Batch
  Operations) show how it is going; see "How is the one-time copy going?" below.
- S3 cannot copy files in Glacier Flexible Retrieval or Deep Archive, so the job leaves them out: S3 stops a job in which more
  than half of the files it tried have failed. The plan says how much is archived, what restoring it costs and how long that takes,
  and how to have it copied after that. Files in the archive tiers of Intelligent-Tiering cannot be told apart, so restore those before
  you apply. Files in the old Reduced Redundancy class are left out too, as S3's job filter does not know it.
- Another account only when `replication_accounts` lists it, never for a KMS bucket yet, and with
  the bucket name typed back. The copies belong to that account. In that account, let the role
  write: `tw-s3 grant DEST-BUCKET ROLE-ARN replicate` (a new grant mode for exactly this; the
  source account must be in that account's `grant_accounts`), and keep versioning on there. Do that
  before a plan with `--existing`: when every file fails, S3 stops the one-time copy and still charges for it.
  A bucket of another account named without `--account`, or a bucket of this account named with it, is refused
  with what to change.
- Keys and owners, said in the plan: a destination's KMS key in another region is refused, one of another
  account is named (its key policy must let the replication role use it); a bucket on S3-managed keys keeps its
  copies on S3-managed keys, also where the destination has a KMS key, and S3 skips (without FAILED) any file
  uploaded with a KMS key of its own; with ACLs on, files another account uploaded fail. There is no command
  that copies or moves single files between buckets.
- `off` stops copying (name typed back); rules made by hand are listed in the plan and replaced
  only with the name typed back. Cross-region plans show data transfer at
  `replication_transfer_cents_per_gb` (2 by default).

**What keeps S3 from copying.** A rule can look right while every copy fails. For a bucket with rules switched on, the bucket
page has a **Replication problem** line for each cause it finds, with what to do:

| What it says | What to do |
|---|---|
| The role S3 copies with is gone, or S3 may not use it | `tw-s3 setup --replication` (then with `--apply`) makes it again or puts its trust back. |
| Versioning is off in this bucket | The bucket's repair plan turns it on. |
| Versioning is off at the destination | Turn it on there; if the tool manages that bucket, its repair plan does. |
| The destination is gone | Set replication to another bucket, or turn it off. |
| The KMS key for the copies is in another region than the destination | Set replication again: the copies then use the destination's own key. |
| The KMS key for the copies is disabled, being deleted or gone | Turn the key on (the AWS command is given), or set replication again. |
| A KMS key refuses the role S3 copies with | In AWS KMS, let the role use the key: `kms:Decrypt` on the bucket's own key, `kms:Encrypt` on the destination's. The line names the role and the key. |
| Object lock is on in this bucket and off at the destination | Turn it on at the destination (`tw-s3 lock`); it can never be turned off again. |

`tw-s3 copy-jobs NAME` says the same on the command line.

**A rule made by an earlier version** may name the copies' encryption key by the key's alias. Copies work until that alias is
deleted, which deleting the stack in AWS does. The bucket page then has a **Replication key** line, and `tw-s3 check` (so the
nightly check too) a difference of that name, with the command that sets the same replication again. `tw-s3 copy-jobs NAME`
says it too. The rule then names the key itself. Do it before you delete the stack.

`tw-s3 check`, and so the nightly check, looks too: a bucket with any of these causes is counted as a difference named
`Replication`, though its settings are as the recipe says. The Buckets list then says **No longer matches your rules**, not In sync, the check ends with
exit code 3, and the bucket's line in the check names each cause with what to do. That costs one more read request a night for each
managed bucket, and a few more only for a bucket with rules switched on. Failed and late counts are not a difference: they do
not say that copies fail now. What the check could not look at (a role or a destination in another account) is said in the
bucket's line and is no difference.

The **Failed copies** line counts what S3 gave up on in the last 7 days. S3 counts only for a rule with S3 replication metrics
on, which AWS charges for, so the rules this tool makes have none and the page says that nothing is counted. With those metrics a
**Copies waiting** line says how many wait and how far the copies are behind; over 24 hours is marked LATE. The tool does not
look at a destination in another account or its key's policy, nor at what the role's own permissions allow. What it could not look at is said
under the Replication line. The nightly check does not look at any of this yet.

**Did the copy work?** The bucket page's Replication line says what each rule covers (folder, tags), which are paused, and
warns when a rule leaves out files encrypted with a KMS key though the bucket uses one. S3 keeps the state of each file,
which you read on your own sign-in:

```bash
tw-s3 files example-bucket --replication
```

A failed file is still fine in its own bucket, but S3 does not copy it again by itself and does not say why it failed. The
usual causes: the destination is gone, has versioning off or refuses the replication role, the role may not use a KMS key,
or only the source has object lock. `tw-s3 copy-jobs NAME` names the cause it finds. A file still waiting 24 hours after it was
written is marked LATE, with the same next step. Fix the cause, then plan the same replication again with `--existing`: it copies every
failed and never copied file.

**Why does it fail, and how is the one-time copy going?** This says what keeps S3 from copying, with what to do, and then reads
the copies `--existing` started for a bucket (S3 keeps them 90 days):

```bash
tw-s3 copy-jobs example-bucket
```

| What it says | What it means and what to do |
|---|---|
| Running, N of M files copied | S3 is at work, or paused it while another job goes first. A second copy to the same place is refused until it ends. |
| Stopped part way | S3 says why, when it does. Fix the cause and plan the same replication again with `--existing`: it takes only what was not copied, and is charged again. |
| Waiting for a yes | S3 does not start it until someone confirms or cancels it in the S3 console (Batch Operations). The tool's own copies never wait. |
| No report | The tool asks S3 for none; `tw-s3 files NAME --replication` marks the files that failed. Where a report was asked for, the line says where it should be; the tool does not open it. |

The bucket page shows the newest copy and any still running or waiting, while replication is on. Turning replication off while
a copy runs says what happens to it. Copies started another way than with this tool are not shown.

Apply makes the plan again from what is there (source and destination), refuses if it changed,
sets the rule, reads it back, and only then starts the one-time copy.

## Archive tiers and inventory reports

**Archive tiers.** S3 Intelligent-Tiering moves objects between its frequent and infrequent tiers by
itself. Its two archive tiers are opt-in: Archive Access after 90 to 730 days without a read, Deep
Archive Access after 180 to 730. Preview on Linux from the project folder:

```bash
tw-s3 tiering example-bucket on --folder raw --archive 90 --deep 180 --plan-file tiering.json
```

- One configuration per scope: `tw-s3-tiering` for the whole bucket, `tw-s3-tiering-` and a short
  hash for a folder. Overlapping scopes of the tool's own are refused; hand-made ones are left alone.
- Without `--archive` or `--deep` the settings `tiering_archive_days` (90) and `tiering_deep_days`
  (180) are used; give only one of them for only that tier.
- An archived object cannot be read until it is restored (3 to 5 hours, or up to 12 from Deep
  Archive Access), so turning tiers on needs the bucket name typed back. Restores are made with the
  person's own sign-in; the tool never touches objects.
- Only objects stored as `INTELLIGENT_TIERING` move (uploaded with that class, or moved there by a
  lifecycle rule); objects under 128 KB never move. `off` removes the configuration; objects
  already archived stay archived until restored.
- The bucket page's Archive tiers line lists every configuration, with its folder, start of a name or tags, and says when the
  bucket's storage moves leave it nothing to archive. The `off` plan names those that go on archiving.

**Inventory reports.** S3 writes a daily or weekly CSV list of a bucket's objects (size, storage
class, encryption, replication, archive tier, object lock) to the region's access-log bucket:

```bash
tw-s3 inventory example-bucket weekly
```

- One configuration per bucket (`tw-s3-inventory`), current versions (`--versions all` for every
  version), under `inventory/BUCKET/tw-s3-inventory/` in the log bucket (setting `inventory_prefix`).
  Reports expire with the logs (`log_retention_days`). The first can take up to 48 hours.
- The log bucket must let S3 write there: `tw-s3 setup --log-buckets` adds that statement to the log
  buckets it makes (and to ones it made before). A log bucket made by hand needs it added by hand.
- Cost: $0.0025 per million objects listed in each report, plus the reports' storage; the plan
  shows the estimate when the Overview knows the object count. Reports list object names, so
  whoever can read the log bucket can see them.

**Did the report come?** S3 does not say when a report fails to arrive. For this tool's own report the bucket page has an
**Inventory reports** line with the date of the last good one:

| What it says | What it means |
|---|---|
| `None there yet` | The report was set lately. S3 takes up to 48 hours; the line says by when one should be here. |
| `Missing` | No report is in the access-log bucket and the time for one has passed, or that bucket is gone. |
| `Late` | The last good report is more than 48 hours past its time (three days old for a daily one, nine for a weekly one). |
| `Unreadable` | The newest report has no manifest after 48 hours, a damaged one, or names a list file that is gone or of another size. |
| `Could not look` | AWS did not let the tool look. This says nothing about the reports. |

- Missing, late and unreadable turn the bucket's page amber, with what to do. When the access-log bucket no longer lets S3
  write, the line says so.
- The last good date is kept in the state folder, so it is still there when the reports have expired or cannot be looked at.
- The tool reads only each report's `manifest.json`, never the lists, which hold the names of your files. The role gets
  `s3:GetObject` on those manifests and listing under `inventory/` only (`ReadInventoryManifests`, `ListInventoryReports`):
  run `tw-s3 setup` again after upgrading.
- `tw-s3 check`, and so the nightly check, looks too: a bucket whose report is missing, late or unreadable is counted as a
  difference named `Inventory reports`, though its settings are as the recipe says. The Buckets list then says **No longer matches your rules**, not
  In sync, the check ends with exit code 3, and the bucket's line in the check has the page's words with what to do. That costs
  one more read request a night for each managed bucket, and a few more only for a bucket with a report switched on. None there
  yet, paused and could not look are no difference. A report that never came is found by the check that keeps its result
  (`tw-s3 check --save`, as the nightly one does): it waits from the first time it saw the report set.
- Reports made by hand or sent to another bucket are not looked at, and the page says so.

**Hidden cost (S3 Storage Lens's free daily report).** The Overview's Hidden cost card shows how much
earlier versions and unfinished uploads hold in each bucket. AWS has no call that returns those two
figures; Storage Lens's free metrics include them. **See the clean-up plan** lists the buckets whose earlier versions cost the
most; `tw-s3 old-versions NAME` goes on from there. It is on by default: `tw-s3 setup --log-buckets`
turns on a free Storage Lens configuration `tw-s3-free` with the log bucket (no advanced
metrics, nothing billed by Storage Lens) whose daily CSV goes to the default region's access-log bucket
under `storage-lens/` (setting `storage_lens_prefix`). With the storage numbers, the tool then reads
only the newest report and only those two figures, priced at list price per storage class.

- The log bucket must let Storage Lens write there: `tw-s3 setup --log-buckets` adds statement
  `S3StorageLensReports` (service `storage-lens.s3.amazonaws.com`, this account and configuration only).
- The tool's role gets `s3:GetObject` on that report folder only, and listing with that prefix only;
  every other object stays denied (`NeverReadObjects` uses `NotResource`). The only other object reads
  are the access logs for Forgotten buckets (below) and the inventory reports' manifests (above). The reports hold bucket names and sizes, never object names.
- The first report arrives within 48 hours; until then the card says so. To leave it off, set
  `storage_lens_report = false` before setup; an existing one is turned off with the API plan action
  `lens` (`"on": false`).

Apply makes each plan again from what is there, refuses if it changed, then reads it back. Setup
gives the tool's role `s3:GetIntelligentTieringConfiguration`, `s3:PutIntelligentTieringConfiguration`,
`s3:GetInventoryConfiguration` and `s3:PutInventoryConfiguration`.

## Backups

Backups are off unless you turn them on, bucket by bucket. Each bucket with backups gets its own
AWS Backup plan: daily, weekly or monthly at 05:00 UTC, each backup kept for the days you choose.
AWS Backup copies the objects; the tool never reads them. It does not take files in Glacier Flexible Retrieval or Deep Archive: the
plan says how much that is, leaves it out of the price, and says how to restore it first, with the days and the cost.

Once per account, preview and then make the backup role (trusted by AWS Backup only, with AWS's
own S3 backup and restore policies) and a backup vault in each region:

```bash
tw-s3 setup --backups
```

Add the `backup_role_arn` line it prints to the settings. Then, on a bucket's page choose
**Set backups**, or preview from the command line:

```bash
tw-s3 backup example-bucket daily --days 35
```

The plan shows the cost: backup storage at the list price (`backup_cents_per_gb_month`, 5 cents
by default) times the bucket's size from the Overview. Changes kept within the retention add to
it; S3 requests made by the backup and restores are charged separately. Apply checks that the
backup plan is still as it was when the preview was made, then reads it back.

`off` removes the plan and needs the bucket name typed back. Backups already made stay in the
vault until their own retention ends; the tool never deletes them. Restores are made in AWS
Backup. Settings: `backup_role_name`, `backup_role_arn`, `backup_vault` (one per region, made by
setup, encrypted with the region's key when `kms_keys` names it by key ARN),
`backup_cents_per_gb_month`. Setup also lets the tool's role pass the backup role to AWS
Backup only, and manage backup plans. It can change or delete only a plan that has the tool's `ManagedBy` tag, so never one
somebody else made.

## Cost tags and savings tips

**Cost tags.** Every bucket carries `Owner`, and project buckets `Project`. Turned on as cost allocation tags in
billing, they let Cost Explorer and the bill split S3 costs by them. Once per organization, in the
management account (or in an account outside an organization), preview and then apply:

```bash
tw-s3 setup --cost-tags
```

It reads which keys are on already and plans only the rest. A key billing has not seen yet (up to
a day after the first bucket carries it) is listed as "will not touch" for a later run. A member
account of an organization is told to run it in the management account. There, use a settings file of that
account's own: one that names another account (`account_id` or `role_arn`) is refused. Costs are split from the
day a tag is turned on, not before. Setting: `cost_tags` (default Owner and Project).

**Savings tips.** Worked out from the Overview's storage numbers and the last nightly check; they
read no AWS and change nothing, and each names the command that plans the change:

- **Cold data in Standard**: a bucket with much in Standard, no transition, and objects kept long
  enough to move to Infrequent Access (`tw-s3 change NAME --transition ia`).
- **Earlier versions piling up**: the bucket grew by `tip_growth_percent` (20) or more over at least
  two weeks while its object count stayed about the same. Earlier versions are kept
  `old_version_days`; the other cause is objects replaced by bigger ones.
- **Request metrics left on**: they cost up to `request_metrics_cents_per_month` a month.

Savings are list-price ceilings for storage, shown as "up to"; a tip appears only above
`tip_min_saving_cents` (100) a month. See them on the Overview (Possible saving card), on each bucket's page, or with `tw-s3 tips`.

## The Overview

The Overview tab reads top to bottom:

- **Header**: the check as a pill ("1 bucket no longer matches your rules" in amber, a tap opens the repair plan where there
  is one; "All as set up" in green) and one line: how many buckets, and when they were checked.
- **Needs you**, most serious first, drawn by a console that knows `needs_first`. With nothing there it says "Nothing needs
  you." and, only when every check passed, "All 8 health checks passed at 02:30 UTC." An older console starts with the numbers.
- **Four numbers**: total size (with the files and the growth), likely cost this month against `monthly_budget_dollars`
  (storage at list price), possible saving with the tips, and **Shared outside this account** (opens the Exposure score, every
  bucket's four checks and what lowers it). Where only a policy written by hand lets somebody in, it counts buckets.
- **Size and cost**: the size over 7, 30 or 90 days beside the largest buckets by size, growth or cost; storage by class beside
  hidden cost (earlier versions, unfinished uploads, buckets with no clean-up rule; a row with something to plan has its own
  button); and History: Data, Cost, Files (Requests not kept by month yet) over 90 days, 1 year or All, the same month last year
  beside each bar, and four stats (`tw-s3 history`).
- **Requests**: requests a minute, refused % with its warn line at 2%, and the time until the first answer, when request numbers
  are on; then a line for each of the first three buckets that have them, the price, and Turn on for a bucket. Each number and
  "Charts over time ›" open the console's charts over time (`/v1/pages/overview/charts`, 7d / 30d / 90d or a dragged
  window; daily numbers, because S3 reports storage once a day).
- **Also in this account**: buckets on S3 Express One Zone, when there are any.
- **Checks and activity**: changes in 24 hours, and how many were made outside Tidewater; **No longer matches your rules** (opens
  each bucket's repair plan, then the forgotten buckets and how long since each was read; where a plan would have no steps, such
  as for a bucket whose copies stopped, See what is wrong opens the bucket's page instead); how much is encrypted and in cheaper
  storage; and the last 24 hours. The console draws the health checks, failed ones first, and recent activity below them.

Every bucket keeps one colour (c1 to c8 by size; the ninth on is grey) in every chart. Opening the page asks AWS
nothing. Needs tidewater-console 0.1.0-375f446 or later.
**Buckets, Regions and Tables** have the same header and small cards. A bucket's row shows In sync or No longer matches your rules,
its size, what it is for, its owner, environment and region; **Repair bucket** on one that differs opens the plan and asks
first. Regions adds storage by region, and says how many of a region's buckets differ.
## Forgotten buckets

The Overview's card No longer matches your rules opens the forgotten buckets: it counts the managed buckets no one has read in `forgotten_after_days`
(90 by default) and what they cost a month. `tw-s3 reads` shows each bucket's last read (no AWS).

- **Where it comes from.** The recipe sends each bucket's S3 server access logs to its region's
  access-log bucket under `s3/BUCKET/`. After the nightly check (`tw-s3 check --save`), the tool reads
  each bucket's new log files from where it stopped the night before (the first night reaches back
  `forgotten_after_days`), at most 20,000 files or 512 MB a night, and goes on the next night.
- **What is kept: counts and dates only.** Per bucket and day: how many downloads (GET, and the source of
  a copy) and writes succeeded; the last day it was read; how far its logs go back. Object names,
  addresses, who asked and anything else in a log line are never kept or shown. A refused read is not a
  read; HEAD and listings are not reads; reads by the tool's own backup and replication roles do not count.
- **Not known yet is never zero.** A bucket whose logs cover fewer days than `forgotten_after_days` and
  has no read yet reads "Not read yet"; a region with no access-log bucket reads "No access logs".
- **The role.** `tw-s3 setup` gives the role `s3:GetObject` on `s3/*` of each access-log bucket and
  listing with that prefix only (`ReadAccessLogs`, `ListAccessLogs`); every other object stays denied.
  Run `tw-s3 setup` again after upgrading so the role gets it. `access_log_reads = false` turns the
  pass off and leaves the role without it.
- **For Costs.** `GET /v1/unused` lists the forgotten buckets, with owner and dollars a month, for the console to pass on
  to the Costs tool. It asks AWS nothing. A bucket S3 is not sure of says so and has no amount. A bucket with the tag
  `Keep` (any value) is left out. After a nightly check the list has a mark of its AWS account (`account`), never the number, so Costs
  leaves out a list of another account. A Costs from before the mark refuses such a list and keeps the last one.
- **Cost.** S3 GET and LIST requests on the log bucket: about $0.0004 per thousand files read.

## Buckets Tidewater doesn't manage

The nightly check keeps a list of them: name, region, the day AWS gives as the creation date, and what is in the way of managing one, if
anything. That is another tool's `ManagedBy` tag, a refusal by AWS, a region that is turned off, or old access tags of Tidewater.
It takes no extra calls to AWS, and a bucket's own tags are not kept. `tw-s3 check --json` has the list as `unmanaged`.
`GET /v1/unmanaged?q=` searches it by name or region, for an editor or an admin: 5 buckets first, then 50 at a time with `&after=` and the
answer's `next`. High-speed buckets are counted, not listed.

## The list for the Catalog tool

`GET /v1/catalog` hands every managed bucket to the Catalog tool, through the console: name, region, the tags `Owner`, `Description`,
`Project` and `Environment`, size, number of files and encryption. It comes from the last nightly check and the last storage reading and
asks AWS nothing. What is not known is left out, never 0. An account number or ARN in a tag is taken out first; one in a bucket's own name
stays. Only the console and its admins get the list. A long list comes in parts of at most 200 buckets: ask again with
`?after=` and the part's `next`. Answer 409 means a newer check came in between: start over. While S3 is off for now or not
connected, the list is empty and says why.

## The tags in use

`GET /v1/tags` tells the console which tags the managed buckets have, how many buckets have each value (`tags`), and each bucket with its
tags (`things`; `total` says how many there are). It comes from the last nightly check, with the changes made here since, and asks AWS
nothing; `read_at` is the time of that check, and null while nothing was read, or S3 is off for now or not connected. Tags that Tidewater or
AWS writes for itself are left out: `ManagedBy`, `DataSensitivity`, `RetentionDays`, `Folders`, `Scope` and names that start with `Tw` or
`aws:`. `own_list` holds the environments and tags of S3's own settings, which the console takes onto its one list. `GET
/v1/forms/tags?id=` and a bucket's name is the form that changes its tags. Everyone with a role for S3 may ask for `/v1/tags`, as the
Buckets page shows them the same tags.

## Exposure

The Overview's card Shared outside this account opens the Exposure score: a score of 100 for how open the managed buckets are, worked out from what
the nightly check already reads (one more call only for a bucket whose ACLs were switched on by hand; opening the page asks AWS nothing). Each bucket gets
four checks:

- **Public access blocked**: all four Block Public Access switches on, on the bucket or for the whole account (S3 takes the
  stricter of the two, switch by switch). A bucket whose own block is off then passes, and its line says that the account's is on.
- **Own account only**: no bucket-policy statement, and no grant in the bucket's ACL, lets another account, or anyone, in. Grants tw-s3 made
  to accounts in `grant_accounts` count too: they are still another account's way in, so they show as
  "review", not "repair". An access point on the bucket that is open to anyone fails it too (its own policy lets anyone
  in and no Block Public Access switch, the point's, the bucket's or the account's, stops it); it is always "review", as the tool never
  changes a point made by hand. A point that only lets in anyone in its VPC is not counted.
- **TLS only**: the policy refuses requests made without TLS (the recipe's `DenyWithoutTLS`).
- **Encrypted**: default encryption on, with a KMS key where the bucket's sensitivity asks for one.

A bucket's score is the weight of its checks that pass; the card shows the buckets' average and what lowers
it most. Weights are the setting `exposure_weights` (40, 25, 20 and 15 by default; a check left out keeps
its default, 0 leaves it out). The check keeps only switch names and counts, never other accounts' numbers.
A bucket the last check could not read is left out and named; before the first check there is no number.
The account's own Block Public Access is read by the check only on a night when some bucket has a switch off (one request), and
kept with that bucket; where the role may not read it (`tw-s3 setup` adds the permission), only the bucket's switches count.
`tw-s3 exposure [--json]` prints the same.

## History by month

The tool keeps each managed bucket's size, object count and storage cost (list price) per day in its state
folder (`history.json`). Days are kept for 13 whole months besides the current one, so every month has the same
month a year before beside it; older days are folded into one row per bucket and month (the month's end values
and what it cost) before they go, so "All" reaches back to the first reading. The first storage reading after an
install reaches back 430 days, once (CloudWatch keeps S3's daily numbers 455 days; the same call as the daily
reading over a longer span, no new permission).

The History card (Overview D) and `tw-s3 history [--metric data|cost|objects|requests] [--range 90d|1y|all] [--json]`
show one row per month for the three stored metrics. Data and Objects are the total on the month's last day read (a bucket deleted or taken
out mid-month drops out), Cost is what the month cost (each day's monthly rate over the month's days). The
current month is marked "so far". Four stats over 12 months: grown, typical month, biggest month and when the next
TB comes at this pace (Data); spent, typical month, biggest jump and against a year before (Cost); objects now,
typical month, most new objects and typical object size (Objects). A month nothing was read in shows no value,
never a zero. With `--metric requests`, the command explains that requests are not kept by month yet. Reads no AWS.

## How to access a bucket

Each bucket page carries two links (contract v1 grows by `links[]`; older consoles ignore it):

- **Open in AWS console**: the bucket's own page in the AWS console, in a new window (the person signs in to
  AWS there; a member account's bucket says to sign in to that account first). Setting `aws_console_domain`
  (`console.aws.amazon.com`; GovCloud `console.amazonaws-us-gov.com`).
- **How to access**: a pop-up card (`/v1/pages/buckets/NAME/access`, a `detail` page). Copy boxes are facts with
  `copy: true` (an older console shows them as plain facts): S3 URI, the recipe's folders, the HTTPS address
  pattern (path style for a name with dots; it says when only signed HTTPS requests work), AWS CLI lines (list,
  upload, download) and boto3 lines (list a folder, download one object). Then who can reach it (as `tw-s3 who`)
  and the KMS note (a KMS bucket's readers also need `kms:Decrypt`, writers `kms:GenerateDataKey`).

`tw-s3 access NAME` prints the same (`--json` for the document). Reads only; in sample mode the console link
says the bucket is made up.

## Tags of your own

New bucket and Change take tags of your own beside the ones the tool writes. A tag is a label like
`project = crm`; the value can be left empty, so a word alone (`test`) is a tag with no value, never an error.

- **Console.** The tags come from the one list in Settings, Tags: the names, the values, and which ones a new bucket needs. The
  form's field says so (`source: "tags"`, contract "Tags from the one list"). Change shows every tag the bucket has, to change or
  remove (field `own_tags`: the whole set afterwards). Tags S3 sets itself are not asked for (`skip`) and stay. An older console, or
  a computer with no list, draws rows of Key and Value instead.
- **The one list.** Every Tidewater tool reads one file (`~/.config/tidewater/tags/tags.toml`, or `TIDEWATER_TAGS_FILE`, or setting
  `tag_rules_file`); Settings, Tags in the console edits it. The environments and projects New bucket offers come from it too.
  `tw-s3 install` starts it with Owner required when there is none. Without the file, S3's settings `environments`,
  `required_tags` and `tag_suggestions` count. A file that cannot be read refuses new plans in plain words.
- **What is refused.** A new bucket needs every required tag ("Pick a cost-center."), and a tag or value that is not on the list is
  refused unless the list allows new ones. A personal bucket has no Project tag, so it is not asked for one. On a change, what the
  bucket has already stays allowed, and a required tag it lacks is only offered.
- **CLI.** `tw-s3 new ... --tag team=blue --tag test` and `tw-s3 change NAME --tag team=red --remove-tag test`. With a list,
  each must be on it, unless the list lets people type their own.
- **API.** `fields.tags` (and `fields.own_tags` for change) takes rows `[{"key": "env", "value": "dev"}]`,
  an object `{"env": "dev"}`, or text, one `key=value` per line or comma.
- **Checks.** Key 1 to 128 characters, value 0 to 256, letters, digits, spaces and `+ - = . _ : / @`; no key
  starting `aws:`, or with `Tw` and a capital letter (the tool's own records); no key twice; at most 50 tags on a
  bucket with the tool's own (S3's limit), checked before anything is changed. A tag already on the bucket is kept as
  it is, whatever another tool put in it.

## Bucket owner picker

The **Owner** field on the New bucket and Change forms is a list of known people and groups, with a typed name
as the fallback (Other…). The Owner tag holds a short slug: a person's sign-in name (`ana.r` becomes `ana-r`, at most 20
characters; their name when the sign-in name makes no slug), or a group's name. The pages show a person as `Ana Ruiz (ana.r)`:

- people and groups named in the settings `owner_people` and `owner_groups` (slug -> display name);
- owners already on managed buckets, from the last check (`owners_from_buckets`, on by default), with how
  many buckets each has;
- the signed-in person, first, marked "you", by the sign-in name the console sends (without one, by their name).

Each choice reads like `Ana Ruiz (ana.r) · person · 1 bucket` or `Sales team · group · sales · 2 buckets`. Two people whose
sign-in names make the same slug (`ana.r` and `ana_r`) are two choices that save the same tag. Where only that tag is known,
the pages show the tag, not one of the two names. The field says `search: true` (contract v1
grows by this optional hint; `placeholder` too), asking the console for a type-to-filter list; a console that
does not know it shows the same choices as a plain list. With no known owner at all it stays a text box.
With `owner_directory` off (the default) nothing reads a directory, and a group is only a name an admin
wrote down; see the next section for the Identity Center list.

On **Change settings**, the field starts empty (keep) and says who owns the bucket now. A new owner changes only the
Owner tag; the bucket's name keeps the owner it was made with (S3 cannot rename a bucket), and the plan says
so. A bucket you already have may keep an owner or project that is no slug, like `Data team`: managing it, the nightly
check and other changes leave that tag as it is. Only a new pick must be a slug. `tw-s3 change NAME --owner SLUG` changes the owner too; `tw-s3 owners [--json]` lists the known owners (reads no
AWS). Sample mode has made-up people and groups.

## Owner list from Identity Center

With `owner_directory = "identity-center"` the Owner list also offers every user and group in AWS IAM
Identity Center, so people pick a real name: the signed-in person first, then everyone by name, and
**Other…** to type a short name that is not there.

- **What the list shows**: the display name and sign-in name of each user, and the name of each group. No IDs, and nothing
  about who is in which group. A user with no display name shows their given and family name, else only the sign-in name.
  A sign-in name that is an email address shows the part before the `@`; when two people share that part, both show the
  whole address. Two people with the same name both appear, each with their own sign-in name.
- **Kept**: those names, the Owner tag each person would get, and one-way fingerprints of each user's ID, sign-in name and
  addresses and of each group's ID, in the state folder (`owner-directory.json`, owner-only) and read again after
  `directory_refresh_hours` (24 by default) when a form needs it. If Identity Center does not answer, the
  last list stays in use and the next try waits a full period. At most 5000 names.
- **Where**: the account's own Identity Center in `identity_center_region` (default: the first region), or
  the directory `identity_store_id` names. Identity Center lives in the organization's management account
  (or its delegated admin account), so the tool's role must be in that account for this to work.
- **Names in the settings win**: `owner_people` and `owner_groups` still apply, and their display name is
  used when a slug is in both.

**What the role could read:** more than the tool uses. The right to list users gives each person's whole entry: the
name, email addresses and other contact details, such as phone numbers and postal addresses, where they are filled in.
AWS can't limit it to names. A role made by the setup file (**Connect AWS** in your browser) has this right from the
start, also while the Owner list is off; a role made by `tw-s3 setup` gets it only with the setting on.

The tool's role needs three read-only permissions for it, which `tw-s3 setup` adds (as the statement
`ReadOwnerDirectory`) when the setting is on: `identitystore:ListUsers`, `identitystore:ListGroups` and
`sso:ListInstances`. Any other Identity Center call is refused by the tool before it is sent.

On Linux from the project folder, read the list again now and show it:

```bash
tw-s3 owners --refresh
```

Sample mode has a made-up directory.

## Who can reach it

A read-only list per bucket of who can reach it and how. On the bucket page see **Who can reach
it** (and a **Reach** line per entry), or on Linux from the project folder:

```bash
tw-s3 who example-bucket
```

First comes **Who can open this bucket**: every user, role and group of the account that can, or might, each with one
level (Read, Write, Read/write, Admin) and the reason: added here, or their own AWS permissions. What can't be told
for certain is "Not sure", with why; it is never left out.

- The account's permissions are read once for all buckets and kept in the state folder (`account-permissions.json`,
  readable by its owner only). The nightly check reads them again, and so does `--check-again`. Disconnecting S3
  (**Settings**, then **AWS connection**) deletes the copy.
- The tool's role needs these rights for it, all read only: `iam:GetAccountAuthorizationDetails` (each user's, group's and
  role's permissions), `iam:SimulatePrincipalPolicy` (AWS's own answer for one user or role, as a second check),
  `kms:DescribeKey`, `kms:GetKeyPolicy` and `kms:ListGrants` on every key in the account (the rules of the keys that lock your
  buckets), and `s3:GetAccessPointPolicyStatus` (whether an access point is open to anyone).
- A role made before this version does not have them, and the list then says that it may be missing people. Nothing changes in
  AWS by itself: the role gets them when you next apply the setup file, or run `tw-s3 setup --apply`.

To read the account again now:

```bash
tw-s3 who example-bucket --check-again
```

Then it lists who can reach the bucket by its own rules, each with what it allows (read, write, delete, list, settings)
and where (the bucket, all objects or a folder):

- grants made by `tw-s3 grant` (and any grant recorded in tags but missing from the policy). One made before today's levels
  says what it lacks: "can read-write, can't delete" or "can read, can't list" (`level` in `--json`);
- other bucket-policy statements, made by hand or by another tool, with their conditions;
- grants in the bucket's own ACL, S3's old permissions, where object ownership leaves ACLs on. A grant to
  everyone is called anyone, and one to "authenticated users" anyone with an AWS account: it is not only yours;
- active IAM Access Analyzer findings in the bucket's region: access from outside the account or
  organization (free analyzers), and roles and users inside that reach it through their own IAM
  policies (paid internal-access analyzers only). A finding for an account the tool granted says so.

Last comes the size of the bucket's policy: S3 takes at most 20 KB, and every grant adds to it (about 0.8 KB for a
person, less for a role). From 16 KB on, `who`, the bucket page, the Access card and a plan that adds to the policy
say what to merge and how much each saves: a grant a wider one already covers, people or roles with the same level and
folder (one grant to a group or role they share), one person's folders (one grant on the folder above them, which also
opens what else is in it), and statements made by hand that differ in one thing only. A plan that would pass 20 KB is
refused with the same list; nothing is merged for you. The same limit holds for an access point's policy.

`tw-s3 check`, and so the nightly check, says it too: from 16 KB on the bucket gets a `Policy size:` line with the same
words (`policy_size` in `--json`). It is no difference: the bucket's status and the check's exit code stay the same.

The tool never makes or changes an analyzer. With none on in the region, the list says what it
cannot see and how to turn the free one on. Anything open to anyone is called out first: a policy statement
for anyone counts as open unless its condition names somebody or somewhere fixed (an account, organization,
role, VPC, endpoint or a narrow address range). "Only over HTTPS" does not. Long lists of names are
shortened here; `--json` has them all. An ACL grant to everyone counts as open unless the bucket's Block Public
Access ignores public ACLs. Where ACLs are on, single files can have ACLs of their own; those are not read, and the
list says so. Every managed bucket has ACLs off, so an ACL there means a change by hand; the bucket page's
**Object ownership** line says which it is. Setup gives the tool's role `s3:GetBucketAcl`, `access-analyzer:ListAnalyzers`, `ListFindings` and `GetFinding` (read only).

With ACLs on, a file another account uploaded can belong to that account. The bucket's account then sees it in lists and may delete
it, but cannot open it, and no policy or grant reaches it. `tw-s3 files` marks such a file "another account's file", and a refused
`get`, `link`, `restore` or `class` says so. Either have it uploaded again with the ACL `bucket-owner-full-control`, or switch ACLs off
(`tw-s3 adopt`, or `tw-s3 check --fix-plan` for a managed bucket). Your own sign-in needs `s3:GetBucketOwnershipControls` and
`s3:GetBucketAcl` for the marks; without them the list still shows.

### Why a bucket is or is not public

The bucket page answers it in a **Public** line, then names the four things that decide it, one line each:

| Line | What it says |
|---|---|
| `Public: account block` | Block Public Access of the whole AWS account: on, off, or what it does not stop. |
| `Public: bucket block` | The same for this bucket. S3 takes the stricter of the two, switch by switch. |
| `Public: bucket policy` | Whether a statement is written for anyone, what it gives, and which block stops it. |
| `Public: bucket ACL` | Off, or whether it has a grant for everyone, and which block stops it. |

- What could not be read is said, never taken as blocked. The answer is then "Yes, unless the account's block stops it", or "Not
  known" when it is the ACL.
- "No, but a single file may be" means that ACLs are on and no block is known to ignore public ones: a file can then have an ACL of
  its own, which the tool does not read.
- "Perhaps" means that the four lines let no one in, but IAM Access Analyzer reports public access. Access points have policies of
  their own, judged on the Access points page.
- The tool's role needs `s3:GetAccountPublicAccessBlock` (read only): run `tw-s3 setup` again after upgrading.
- `tw-s3 who`, the Access card, How to access, the access points and the Exposure score count the account's block too, so they
  agree with these lines: a bucket whose own block is off reads "public access blocked" when the account's is on, and its
  statement or grant for anyone is said to be stopped by the account's block. `who --json` keeps `public_off` for the bucket's
  own switches and adds `account_off` for the account's. Where the account's block could not be read, only the bucket's counts.

## When a bucket's KMS key does not work

A bucket can be set up as its recipe says and still be shut: when its KMS key is turned off or gone, S3 cannot read the files
encrypted with it and refuses new ones. The bucket page then has a **KMS key** line, and `tw-s3 check` counts it as a
difference named `KMS key`, with what to do:

| What it says | What to do |
|---|---|
| Disabled | Turn the key on; the AWS command is given. |
| Being deleted, with the day | Cancel the deletion before that day, then turn the key on. After it, every file encrypted with the key is lost for good. |
| Not there | The key was deleted or never was. Name a working one in `kms_keys`, then repair the bucket. |
| In another region | S3 only uses a key in the bucket's own region. Name one there in `kms_keys`, then repair. |
| Without its key material, or cut off from its key store | Import the material again, or connect the store, in AWS KMS. |
| Another AWS account's key | That account decides whether it works. No difference in the check when your `kms_keys` names that very key and it works. |

**Directory buckets and table buckets** say the same. For a directory bucket (S3 Express One Zone) it is in `tw-s3 check` and the
last check shown on its page; for a table bucket it is in `tw-s3 tables show NAME` and on its page. The tool has no repair plan
for these two kinds, so for a key that is gone or in another region the words do not point at `kms_keys`: S3 keeps the key a
directory bucket was given, so a new directory bucket is made with a working key; a table bucket is given a working key with
`aws s3tables put-table-bucket-encryption`, which only tables made after that use.

S3 keeps a data key for a short while (S3 Bucket Keys), so a bucket may go on working for some minutes after its key is
turned off. The tool only looks (`kms:DescribeKey`, each key once a check); it never turns a key on or off and never cancels or
starts a deletion. Setup allows the look for the keys in `kms_keys`; about any other key of your account it says that it could
not look. A key that only old files use is not looked at: `tw-s3 files NAME --encryption` shows each file's key.

## Requester Pays and transfer acceleration

Two S3 settings that change who pays, or how much. Each has a line on the bucket page. The tool only shows them: the recipe
sets neither, a change by hand is no difference in the check, and you change them in the S3 console.

- **Requester Pays**: off means this account pays for every request and download. On means another account pays for its
  own, and S3 refuses it unless the request agrees to that (`--request-payer requester` in the AWS CLI). Storage, your own
  account's requests and share links made by your people stay on this account's bill. `tw-s3 files` says under the list when
  it is on for your bucket, if your sign-in may read the setting (`s3:GetBucketRequestPayment`).
- **Reading another account's Requester Pays bucket**: `files` and `get` refuse it unless you add
  `--agree-to-pay OWNER`, where OWNER is the twelve-digit account that owns the bucket. S3 then charges your account for
  that one command, and the answer says whether it did. You still need access from the owner. No other command takes the
  option, and no setting turns it on for good.
- **Copies**: a replication plan says who pays. S3's copying is charged to the source bucket's account, also when the bucket is
  Requester Pays. S3 does not copy to a Requester Pays bucket in another account; the tool cannot look there, so the plan asks you to check.
- **Transfer acceleration**: when on, requests sent to `NAME.s3-accelerate.amazonaws.com` go through AWS's edge locations
  and cost extra per GB; the usual address works and costs as before. Once on, S3 can only suspend it. tw-s3 itself
  never uses the accelerated address, even when your AWS profile sets `use_accelerate_endpoint = true`: its downloads,
  uploads and share links always cost as usual. The page says **not available** when S3 cannot have it for the bucket: a
  name with dots, a directory bucket, or a region where AWS does not offer it (AWS GovCloud (US), China). `tw-s3 adopt`
  says when it is on and leaves it as it is.

Setup gives the tool's role `s3:GetBucketRequestPayment` and `s3:GetAccelerateConfiguration` (read only). Until you run
`tw-s3 setup` again after upgrading, the two lines say that a permission is missing.

## Data protection: versioning and object lock

The New bucket form and each bucket page show one **Data protection** group (field and fact hint
`group: "Data protection"`; a console that does not draw groups shows the same fields side by side):

- **Versioning**: always on for a managed bucket (part of the fixed recipe). The form shows it so people
  see it; the plan refuses anything but on. The bucket page reads the bucket's real state: on, suspended
  or never turned on (the last two also show as a difference for the nightly check's repair plan).
- **Object lock**: off, S3's governance mode or compliance mode, and **Lock days** (below). The bucket
  page reads the real state for every managed bucket, not only those the tool made with a lock: off;
  "governance mode, 30 days"; on with no default lock; or "could not read just now" when S3 refuses.

The facts change nothing. A versioned bucket with no lock also offers **Turn on object lock** (below).

On the New bucket form the group is **locked at the safe defaults** (the hint `locked` on its first field; console
contract section 4, "Locked groups"): one greyed box, "Object lock off · earlier versions kept", until the person presses
Change protection, ticks the box and unlocks it. The form sends `protection_locked`: `true` while locked, `false`
once unlocked. The plan keeps the lock too: unless that entry is left out (an older console, plan input by hand) or
is a plain `false`, object lock and lock days are not read at all and the bucket is planned without a lock.

### Object lock

Object lock stops anyone deleting or overwriting an object version for a set number of days after it
is written. It can never be switched off again. Choose it for a new bucket (`tw-s3 new ... --object-lock`,
or **Object lock** on the New bucket form), or turn it on for an existing one (next section).

- **S3's governance mode** (the default): a lock can be lifted only by someone holding the special
  `s3:BypassGovernanceRetention` permission. The tool's role never has it. Choose it to guard against mistakes.
- **Compliance mode** (`--object-lock compliance`): cannot be undone. Until a version's lock runs
  out, no one can delete or overwrite it or shorten its lock, not even the account's root user, and
  the bucket cannot be deleted. The plan says so, and making it needs the bucket name typed back
  (`--confirm NAME` on the command line). Choose it only when a rule says that no one may have a way out.
- **Legal hold**: set on single file versions by hand, in either mode or with none. It has no end date and keeps the version
  until someone removes it, also after its retention ended. The tool shows holds (`tw-s3 files NAME --versions
  --object-lock`) and never sets or removes one. A bucket with a held version cannot be emptied or deleted.

`tw-s3 undo` refuses a lock. The undo note of an apply that set one says what stays: the lock itself, and every version
written with it until its days are over.

`--lock-days` sets how long each new version stays locked (needed where files are kept until deleted); it defaults to the bucket's retention
and may not be longer (lifecycle removes a version only once its lock has run out). There is no
charge for object lock itself; locked versions are billed for storage until they can expire.

### Object lock on an existing bucket

S3 lets object lock be turned on for an existing bucket while versioning is on (every managed bucket
keeps it on). The bucket page's Data protection group offers **Turn on object lock** when versioning is on
and the lock is off; the form asks for the mode (S3's governance mode by default, or compliance mode)
and Lock days. Leave them empty to lock files for as long as they are kept; if files are never deleted, enter a number of
days (an empty box is refused then, and nothing changes). On the command line:

```bash
tw-s3 lock NAME [MODE] [--lock-days N]                           # the plan (dry run); MODE: S3's governance mode (default) or compliance
tw-s3 lock NAME --lock-days N --apply --confirm NAME             # make it
```

- The plan has two calls: the bucket's default lock (PutObjectLockConfiguration), then its tags with
  `TwObjectLock`, so the nightly check, Change and the repair plan treat it as a bucket made with the lock.
- Its first note says object lock **cannot be turned off** and versioning can never be suspended; applying
  always needs the bucket name typed back, in either mode. Compliance mode keeps its own extra warning.
- Only object versions written afterwards are locked; what is already in the bucket is not.
- Refused: a lock already on (set by the tool or not), versioning not on (run the repair plan first),
  a bucket S3 is emptying, and a bucket that copies to another (turn replication off first: S3 copies
  locked objects only to a bucket with object lock too).
- No new permissions: `s3:PutBucketObjectLockConfiguration` is already in the role.

The lock is recorded in the `TwObjectLock` tag; the bucket page shows it, and the nightly check
reports (and its repair plan puts back) a default lock changed by hand. A change keeps the lock and
refuses a retention shorter than it, naming the days to keep. A locked bucket replicates only to another locked bucket.
Setup gives the tool's role `s3:GetBucketObjectLockConfiguration` and
`s3:PutBucketObjectLockConfiguration` (the bucket's default only; locks on single objects stay
refused). Run `tw-s3 setup` again before using it.

## Emptying a bucket

`tw-s3 empty NAME` (or **Empty** on the bucket page) has S3 itself remove everything in a managed
bucket, so it can then be deleted. The tool leaves object removal to S3: the plan
replaces the bucket's lifecycle with two expire-everything rules (`tw-s3-empty`: current objects
after 1 day, earlier versions 1 day after they stop being current, unfinished uploads after 1 day;
`tw-s3-empty-markers`: the delete markers left with nothing behind them) and tags the bucket
`TwEmptying=<day it started>`.

- What S3 removes cannot be brought back, so applying needs the bucket name typed back
  (`--confirm NAME`). The plan says so in capitals.
- S3 runs lifecycle about once a day: a few days in all. Lifecycle removals have no request charge.
  Objects in Infrequent Access or Glacier classes removed before their minimum storage time are
  charged for the rest of it (the plan says so when the bucket has transitions).
- With object lock, a version goes only once its lock runs out (the plan gives the lock days).
- Everything written meanwhile is removed too. All guardrails stay on.
- AWS Backup recovery points are kept. S3 does not replicate lifecycle removals, so copies in
  another bucket stay.
- While it runs, the bucket page shows **Emptying** with the day it started, the nightly check
  expects the empty rules (and its repair plan puts them back, again with the name typed back), and
  `change` is refused.
- `tw-s3 empty NAME --stop` (**Stop emptying**) puts the recipe's lifecycle back and removes the
  tag; what is left is kept. It needs no name.
- When S3 is done, `tw-s3 delete NAME` as usual (it checks again that the bucket is empty).

No new permissions: the tool's role already sets lifecycle and tags.

## Size alerts

S3 has no size quota, so a size limit here only makes the tool say so: over it, the Overview (an
**Over size limit** card and a **Size limits** check) and **Needs you** (one item per bucket, with
**Change the size limit**) show it. Nothing is blocked and nothing is removed.

A bucket's limit is, first found: its own tag `TwSizeLimitGB` (whole GB), the setting `size_limits`
(bucket name to GB), or the setting `size_limit_gb` for every other managed bucket (0, the default:
none). The Overview also says when a bucket reaches `size_warn_percent` (90) of its limit.

```toml
size_limit_gb = 0                     # every managed bucket; 0: none
size_limits = { "my-bucket" = 500 }      # by bucket name, in GB
size_warn_percent = 90
```

- Set a bucket's own limit with `tw-s3 limit NAME 500` (or **Set a size limit** on the bucket page);
  `tw-s3 limit NAME off` removes it. The plan is one `PutBucketTagging` call; no name typed back.
  Other plans keep the tag; `change --tag` will not set or remove it.
- The size is the Overview's storage number (CloudWatch, all storage classes and earlier versions, once
  a day), so an alert can be a day late. `tw-s3 sizes` lists the same from the state folder.
- No new permissions.
