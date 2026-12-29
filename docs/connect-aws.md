# Connect AWS

How the setup in your browser connects Tidewater S3 to your AWS account, step by step, with the names of the buttons
as the pages show them. It is part of [Install](../README.md#install): the console's setup shows it after
**Create the admin account**.

To connect S3, you go to AWS once. There you give AWS a small setup file, AWS makes three things, and a link on AWS's
page brings the setup on to its next step. Tidewater never gets your AWS password, and nothing is made in AWS until you
choose **Submit** on AWS's own page.

You don't need IAM Identity Center for this, and you don't need the AWS command line. You sign in to AWS the way you
normally do, with a sign-in that may make roles (an administrator's).

All the tools you choose share one setup file and one stack in AWS, named `tidewater`. You can also add S3 later, from its own page in
the menu. If your other tools are in that stack, you update it with the new setup file, so they stay connected. If you connected S3
with an earlier version, it keeps the stack of its own (`tidewater-s3`, or `tidewater`).

## Before you start

- Make the admin account first ([Set up the console](../README.md#3-set-up-the-console)).
- Use a browser on the same network as the computer that runs Tidewater: AWS's link back goes to that computer's
  address.

Your progress is saved: you can close the page and come back, and **Finish later** is on the pages that wait for AWS. The box
**Your choices**, beside the pages, shows what you chose so far.

## The steps

### 1. Which tools do you want?

Tick **Amazon S3**. The line under it says what it may do. **See all** opens the card
**What Tidewater may do with Amazon S3**: what Tidewater can and can't do, what it costs and how to undo it.
**All the details**, on that card, has the full texts and what gets made. **Show the exact rules**, in there, shows the rules
AWS enforces. Tidewater can see the names of the roles
and users in the account and can't change them, and the names of its private networks (VPCs), which it can't change
either. It offers them in a list on Give access and New access point. AWS's lists include some basic details of each
(such as a role's trust settings or a network's address range): Tidewater uses only the names, with the ARN or id
that goes with each, and keeps them in memory only.

Tidewater can also read each user's, group's and role's permissions, ask AWS whether one of them would be allowed something,
and read the rules of the account's encryption keys. That is how it shows who can open a bucket. It can only read them: it
can't change anyone's access. It keeps a copy on this computer, readable only by the user Tidewater runs as, and
disconnecting S3 deletes it. A role made with an earlier setup file gets these permissions when
[its stack is updated](#updating-the-stack-of-a-connected-install).

Tidewater can also read the people and groups in your IAM Identity Center sign-in list, if the account has one, and who
is in which group. The role has this permission from the start, also while **Owner list from Identity Center** is off. For
each person AWS gives the whole entry: the name, email addresses and other contact details, such as phone numbers and
postal addresses, where they are filled in. AWS can't limit the permission to names. Tidewater asks only when the Owner list
is on. In its own list it keeps the names and sign-in names, and one-way fingerprints (never the values) of each person's user ID and
addresses. It can't change the sign-in list.

Press **Next: choose how to sign in**.

### 2. How do you want to sign in from now on?

This is about how people sign in to Tidewater, not about S3. Pick one, then press **Next: check your choices**. If you pick AWS,
the setup does that part last, after S3 is on.

### 3. Check your choices

Nothing has happened in AWS yet. The page lists everything you chose.

- **Region** is where Tidewater makes new things, such as buckets: usually the region closest to the people who will use
  them. If you're not sure, keep the one shown. To pick another, press **Change** beside it.
- **AWS account that Tidewater manages**: you choose it on AWS, in the next step. Your buckets will live in that account,
  and it pays AWS for them. When another tool is on already, S3 uses the same account.

One setup file is made for all the tools you chose, so you go to AWS once for all of them.

Press **Confirm and set up**. Tidewater then installs S3 on this computer, if it isn't there yet. You don't have to wait: the
steps on AWS show as soon as S3 is installed.

### 4. Confirm on AWS

This page lists what to do on AWS, in short. The same steps are below, in the same order, with more detail. AWS opens in a
window of its own, and every button that opens AWS uses that one window, so the steps stay in view.

**No AWS account yet?** Press **I need a new AWS account** on this page, then **Open AWS sign-up**. Have an email address, a card and
your phone ready; it takes about 10 minutes. At the end choose **Complete sign up** on AWS's page, then come back and press
**Next**. Write down the email and password you chose: that sign-in owns the account. AWS can take a few minutes to switch a
new account on.

**Want your buckets in an account of their own?** Make that account in AWS first: open AWS Organizations in your main account and
choose **Add an AWS account**. Then use that account in the steps below.

If AWS says that a stack named `tidewater` or the role `tidewater-buckets` already exists, another Tidewater may be
using this account. The role can also be in a stack named `tidewater-s3`, which an earlier version made for S3 alone. AWS refuses the
new stack until the old one is deleted. Deleting it cuts every tool in it off from AWS until it is connected again: open the
stack's **Resources** tab first, which lists what is in it. Buckets and files stay, and so does the encryption key. If it is a
leftover from an earlier try, delete it in AWS: open CloudFormation in the region it was made in, choose the stack, then choose
**Delete**. Then upload again. If another computer uses it, pick a different account for this one.

#### Open AWS in the account you want Tidewater to manage

Press **Open CloudFormation in AWS**. If AWS asks you to sign in, sign in to that account. If you signed in with the account's
email address (the root user) and you have your own user, sign in as that instead. AWS then shows its page **Create stack**.

- **Another account?** Sign out of AWS, then use this button again.
- When Tidewater already knows the account, because another tool is on, the page shows its number and the step is called
  **Open this account in AWS**. If AWS asks for a role, choose an administrator role.
- When Tidewater knows only your AWS sign-in page, there are two buttons. **Open your AWS sign-in page** comes first: choose the
  account there, then an administrator role. When you see the account, close that tab and press **Open CloudFormation in AWS**.

#### On the page "Create stack", upload the setup file

First check the account number at the top right of AWS's page. Press **Download the setup file** in Tidewater: your browser
saves it as `tidewater-setup.json`, usually in your Downloads folder. On AWS choose **Upload a template file**, pick the file,
then choose **Next**.

The setup file is a plain text file made on this computer. It holds every tool you chose, with your answers already inside. **What’s in the setup file?**,
under **Need help?**, says what it holds. AWS keeps a copy of it in a private bucket in your own account; that is how AWS works
with uploaded files.

#### On the page "Specify stack details", check the stack name

**Stack name** must be `tidewater`. If the box is empty, press **Copy** beside the name in Tidewater and paste it there.
There is nothing else to fill in: your answers are in the file. Then choose **Next**.

#### On the page "Configure stack options", tick the box that starts "I acknowledge"

It's at the bottom. Then choose **Next**.

**Why AWS asks for the tick:** the setup file makes a role, and AWS wants you to notice whenever a file does that.
S3's role is `tidewater-buckets`, the limited one described in step 1. Each other tool has its own roles. The tick makes nothing by itself.

#### On the page "Review and create", choose Submit

The button is at the bottom. **View template** shows the file itself.

This is the moment you agree, and the moment things get made: nothing exists in AWS until you choose **Submit**.

#### On the page of your stack, open the tab Outputs

AWS opens this page after **Submit**. Wait about 2 minutes, until it says **CREATE_COMPLETE**. Use the round refresh arrow if it
doesn't change by itself. Then open the link in the row **FinishInTidewater**. The Tidewater window you started from shows the
next step by itself, with nothing to copy or paste. If AWS's window stays open and says **Amazon S3: done on AWS**, you can
close it. **Can’t find that window?** Press **Go on here instead**.

**Closed that page?** In AWS, open CloudFormation. At the top right, choose the region you picked. Then choose the stack
`tidewater` in the list.

If it turns red instead, nothing is left half-made. See **Did AWS show an error?**
[below](#when-something-doesnt-go-as-written). If the link doesn't work, see **The link on AWS didn’t bring me back**, in the
same place.

### 5. Is this the AWS account you want to use?

The page shows the number of the account the setup file was used in. Nothing is connected until you say yes. To check it,
choose your name at the top right in AWS. The number there must be the same. You don't see this question when Tidewater already
knows the account: it then compares the number itself.

- The same: press **Yes, test the connection**. Testing changes nothing in AWS.
- Your company's main account: AWS advises keeping work out of it.
- Another account: press **No, it’s the wrong account**. The page **Start again in another AWS account** says what to do: open the
  account you want, and upload a new setup file there. The first file no longer works. Press **Next: confirm on AWS** for the
  new one. **Remove the stack from account …**, on the same page, says how to remove what was made in the first account.

If another tool is on and the stack was made in another account than that tool's, the page says **Amazon S3 isn’t connected**. It
shows how to delete that stack and make it in the right account.

### 6. Amazon S3 is on

The page shows the AWS account that Tidewater manages and how many buckets it found. When S3 was the last tool and nothing else
is left, the page is called **Tidewater is ready**, and **What the test showed** lists:

- **This computer signed in by itself**: without your password, and without you.
- **It can see your buckets**: with how many there are.
- **It was refused when it tried to open a file**: the proof that your files stay yours. In an account with no bucket
  yet, this one reads "Trying to open a file" and stays unproven until there is a bucket.

If you chose more tools, the button leads to the next one. If you chose to sign in with AWS, that part comes now, or later with
**Do this later**. Otherwise press **Open Tidewater**. S3 checks your buckets by itself, and again every night.

## What gets made, and what it costs

AWS makes these in one bundle, which it calls a stack, together with what your other tools need. The stack is named `tidewater`. If
you connected with an earlier version, S3 has a stack of its own, named `tidewater-s3` or `tidewater`, and keeps it.

| What | Its name in AWS | Cost | Why |
|---|---|---|---|
| A role that only Tidewater uses | `tidewater-buckets` | Free | It holds the rules about what Tidewater may and may not do |
| A way for this computer to sign in by itself | `tidewater-buckets-connect` and `tidewater-buckets-machine-…` | Free | So Tidewater keeps working after you close the browser. It can only use the role above |
| A key that encrypts your buckets | `alias/tidewater-buckets` | About $1 a month | Your files are locked with a key that belongs to your account |

What AWS will charge a month: **about $1**, plus AWS's normal price for the files you store. Tidewater itself is free.

On AWS's **Resources** tab S3 has five lines: `S3Role`, `S3ThisComputer` and `S3ThisComputerProfile`
(together, this computer's sign-in), `S3BucketKey` and `S3BucketKeyAlias` (the key's name, a line of its own and free). In a stack of
S3's own the names are the same without `S3` in front, and the role is `TidewaterRole`.

The role can make buckets and manage their settings, show sizes, costs and the history of changes, and delete a
bucket only when it is empty. It cannot open, copy, change or delete your files, and it cannot touch the rest of your
account. The rules are in the role, where AWS enforces them; AWS shows them under **View template** before you
create anything.

That is the level **Manage**. With a console that offers it, you can pick **View** instead: the role then only reads your buckets'
settings, sizes and costs, the history of changes, and who can open a bucket. It can change nothing, and the stack makes no key. S3's pages
then show no button that changes something. **Change what it may do**, in Settings > Amazon S3, goes from one level to the other: you
give the same stack another setup file. A stack that has the key keeps it when you go down to View, so your files stay readable and new
uploads go on working; the key goes on costing about $1 a month. At View every bucket in the
account shows its size, costs and safety, and sizes are read once a day; at Manage only the buckets Tidewater manages do. At both
levels the role may read the policy, encryption and clean-up rules of every high-speed bucket (S3 Express One Zone) in the account; it
changes or deletes only those with Tidewater's tag. A role from an earlier setup file reads only those with the tag, so at View another
high-speed bucket says "Could not be read at the last check" until you update the stack.

## Updating the stack of a connected install

A new version of Tidewater can come with a new setup file, for example with a permission the role needs. `apt` updates the
program, never your AWS account: the role stays as it was until you update its stack. Do this when the changelog
(CHANGELOG.md) says that the stack needs the new setup file, or when a page says that AWS refused and that you should update
the stack. Until then Tidewater goes on working with the old role; only what needs the new permission doesn't work yet.
Don't disconnect first, and don't delete the stack: an update keeps your connection and your key.

**These steps are only for a stack of S3's own**, from an earlier version. Look at the stack's **Resources** tab: if `S3Role` is there, the
stack holds all your tools. Then don't use the file from step 1 below: it holds S3 alone, and would take your other tools out. That
stack needs a setup file for all tools, from the console.

### 1. Get the new setup file

Update Tidewater first ([Upgrade with apt](../README.md#upgrade-with-apt)): the file comes from the version installed.
Once this computer is connected, the setup pages no longer offer the download, so make the file with one command, on the
computer that runs Tidewater. It writes `tidewater-s3-setup.yaml` in the folder you are in. It asks AWS nothing and changes
nothing else:

```bash
/opt/tidewater/s3/python/bin/python3 -I -c "import tidewater_s3.connect as c; print(c.template(), end='')" > tidewater-s3-setup.yaml
```

This file has no answers inside: AWS keeps the ones your stack already has. Use it only for an update, not to connect
a computer. If your browser is on another computer, copy the file there. It holds no password or key.

### 2. Give it to AWS

1. In the console open **Settings**, then **AWS connection**, then **S3 settings**. The
   card **AWS connection** shows the **Account**, the **Region** and the **Stack**: you need all three in AWS. Only look here.
   Don't press **Disconnect S3** or **Connect it again**: an update needs neither.
2. Open AWS in a new tab and sign in to that account, with a sign-in that may change roles (an administrator's). Type
   `CloudFormation` in the search box at the top of AWS's page and open it. At the top right, pick the region the card shows.
3. Under **Stacks**, choose the stack the card names (`tidewater-s3`, or `tidewater` if you connected with an earlier
   version), then **Update**. If AWS asks how, choose **Make a direct update**.
4. Choose **Replace existing template**, then **Upload a template file**. Choose **Choose file**, pick the new
   `tidewater-s3-setup.yaml`, then choose **Next**.
5. **Parameters**: change nothing. AWS fills in the values your stack has now. Another value here can cut this computer
   off from AWS. Choose **Next**.
6. On the options page change nothing. Tick the box that starts **I acknowledge** (AWS may show it on the last page
   instead), then choose **Next**.
7. On the last page, look at the list of changes (**Change set preview**) before you agree. Unless the changelog says
   otherwise, it names only `TidewaterRole`, with **Modify**, and no replacement. If it names `BucketKey`,
   `BucketKeyAlias`, `ThisComputer` or `ThisComputerProfile`, or says that something is removed or replaced, choose
   **Cancel**: nothing has changed yet. Usually a value on the Parameters page was changed.
8. Choose **Submit** (some of AWS's pages call it **Update stack**). This is the moment the role changes.

### 3. Check that it worked

- The stack's status goes from **UPDATE_IN_PROGRESS** to **UPDATE_COMPLETE**. Use the round refresh arrow if it doesn't
  change by itself. You don't need the link in **Outputs** again: this computer is still connected.
- In Tidewater, open the page of one of your buckets. It opens as before, and nothing says that the connection to AWS
  is gone. Then open again what needed the new permission. AWS can take a few minutes to use the new rules.

If AWS says that there are no updates to perform, the stack already has this file, and there is nothing to do. If the
status ends in **UPDATE_ROLLBACK_COMPLETE**, AWS put the old role back and Tidewater works as before: the **Events** tab
has the reason, in the first line in red.

### What changes, and what stays

| | After the update |
|---|---|
| The role `tidewater-buckets` | Has the rules of the new setup file. Rules changed by hand in the stack's own policy can be overwritten. If an earlier setup file let S3 read the monthly budget, that permission goes |
| This computer's sign-in | The same. You don't connect again |
| The encryption key | The same key, at the same cost |
| Your buckets, files and the access you gave | Not touched |
| Cost | The update is free |

## Turn off for now

To stop S3 from using AWS for a while, turn it off for now. In the console open **Settings**, then **AWS connection**, then
**S3 settings**, and press **Turn off for now**. It needs a console that shows this button.

- S3 sends nothing to AWS: not from its pages, the nightly check or `tw-s3` commands, also after a restart or an update. A
  change that is being made stops at its next step.
- This computer keeps its key, and nothing changes in AWS. Your buckets and files stay, and so do their costs.
- Whoever takes over this computer could use the key until you delete the stack in AWS.

To go on, press **Connect again**. S3 asks AWS once whether it still accepts this computer. You don't need a new stack. If AWS
says no, the stack may have been deleted or changed: look at it in AWS, try again, or set up S3 again.

When you are done with S3 on this computer, disconnect it instead. That works while it is off for now too.

## How to undo it

In the console open **Settings**, then **AWS connection**. It has a row for each tool
that connects to AWS, and each is connected by itself: disconnecting S3 leaves the others as they are. Do both:

1. **Disconnect S3.** In the row of Amazon S3 press **Disconnect**, then **Disconnect S3**. The same button is on S3's own
   settings page (**S3 settings**), with the account, the region and the stack. This takes S3's sign-in and its key away from
   this computer, so S3 can't sign in to AWS again. It also deletes what S3 read from AWS and kept here: the names, sizes,
   costs and settings of your buckets, the names of people and groups, and the numbers behind the charts, so the charts start
   again when you connect again. The history of changes made with Tidewater and your settings stay. It removes nothing in AWS. S3 stops using AWS
   at once: a change that is being made stops at its next step, and its page says what was made.
2. **Delete the stack in AWS.** S3's settings page now shows **Next: delete S3’s stack in AWS**, with the account and the steps.
   Press **Open the stack in AWS** (it opens in the AWS window) and choose the stack the page names (`tidewater-s3`).
   Choose **Delete**, then confirm it. It's gone when it is no longer
   in the list, and so are the role and the computer's sign-in. Back in the console, press **I’ve deleted the stack**: until
   then the page keeps showing which one it was.

What stays:

- **Your buckets and files.** They are never deleted by this.
- **What you set on a bucket.** It is on the bucket itself, not in the stack, and Tidewater can't change it from here once
  this computer is disconnected. Turn off what you don't want first, on the bucket's own page:
  - Access you gave: people, roles and accounts keep it.
  - Request numbers: they go on costing about $4.80 a month for each bucket that has them on.
  - Notifications, archive tiers and access points go on working.
  - Copies, backups and reports go on being made, and AWS goes on charging for them.
  - A bucket's lock can't be turned off, before or after. Locked files stay locked until their time is up.
- **The key.** It is kept, so files locked with it can still be read. It goes on costing about $1 a month until you
  delete it yourself in AWS (Key Management Service, where a key is scheduled for deletion). Do that only when no
  file needs it any more: files locked with a deleted key cannot be read again, by anyone. The key's name,
  `alias/tidewater-buckets`, goes with the stack. Your buckets name the key itself, so you can still add files to them.
  A bucket set up by an earlier version may name the key by that name: repair it on its page before you delete the stack.
- **A bucket whose name starts with `cf-templates-`.** AWS made it to hold the setup file you uploaded. Files uploaded for other
  stacks are in the same bucket, so look before you delete it.
- **On this computer: the settings and the notes of past checks and changes,** with your AWS account number in them. They go when
  you purge the packages (`sudo apt purge tidewater-s3 tidewater-console`).

Removing the package from the computer removes nothing in AWS, so disconnect first. apt then prints what is still in
AWS, after a disconnect too. To use Tidewater with AWS again, take S3 out of AWS first, as in step 2: AWS refuses a second stack in the same account, because the
role `tidewater-buckets` already exists. Then
press **Connect S3** on S3's settings page and connect again; that makes a new stack and a new key.

## When something doesn't go as written

All of these start from the page **Confirm on AWS**.

- **Did AWS show an error?** (under **Need help?**) If AWS can't make one of the things, it stops and removes what it had
  started, so nothing is left half-made. Open the **Events** tab on AWS's page and look for the first line in red. The usual
  two: your AWS sign-in may not make roles (use an administrator's sign-in, or send the file to the person who has one), or
  `tidewater-buckets` already exists (another Tidewater stack in this account made it: see
  [step 4](#4-confirm-on-aws) before you delete it). Then choose **Delete** on the failed stack, come back and press
  **Open CloudFormation in AWS** again.
- **AWS didn’t open the right page?** Press **Open it another way**. It shows a longer page, where the button is called
  **Go to AWS**. **Walk me through AWS’s pages with AI** is there too: a text to copy into an AI assistant of your choice.
  Tidewater sends nothing itself.
- **The link on AWS didn’t bring me back.** For example, you were on another computer. In AWS, open CloudFormation, choose
  the stack `tidewater` and open the tab **Outputs**. Copy the value in the row **TidewaterConnection**, paste it, type the
  number of the AWS account you used if the page asks for it, and press **Test the connection**. The value says where the role
  is. It isn't a password, and it is no use to anyone without this computer. Never paste an access key: Tidewater never needs
  one, and the page clears it.
- **Someone else manages AWS.** It opens the page **Someone else does the AWS part**, with a message to send with the setup
  file. They make the stack and send you back one value, and the account number if the page asks for it. You can close the page
  and fill in what they send when they answer. They never need this computer.

After the test, "This computer couldn’t sign in" means AWS answered but did not accept this computer. Nothing was
changed. The usual cause is that the stack was made for a different computer, or was deleted: open the stack named
`tidewater` (`tidewater-s3` if S3 has a stack of its own) in AWS and check that it says **CREATE_COMPLETE**, then press
**Test again**. **Show AWS’s exact answer** shows what AWS said.

## For the curious

How the computer's sign-in works, and the same setup from the command line: [Machine identity](machine-identity.md).
