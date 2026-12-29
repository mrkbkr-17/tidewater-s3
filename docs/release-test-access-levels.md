# The owner's last test before release: access levels on real AWS

For the owner, by hand, on real AWS. Everything before this was proved on made-up data only. It takes about 45 minutes.
You give one test role access at each level from the console, then try things **as that role** in a terminal. Each step
says what must happen. **Anything else is a fail: stop, and keep the words you saw.**

"NAME" below is the test role's ARN, as the page shows it. Commands: run them one at a time, in Bash, on your Linux
machine, in any folder.

## Before you start

1. **The version under test is installed**, and the setup file's stack in AWS is updated with the setup file of that version.
   Step 6 needs this: only the newer role has the right it tests.
2. **Two new test buckets**, made in the console (Amazon S3 > Buckets > New bucket, then Continue and Create bucket):
   the first with *Standard encryption*, the second with *Your own encryption key*. Leave object lock off: it can never be
   turned off again. Use no bucket that holds real files.
3. **A test role with no rights of its own**: in the AWS console, IAM > Roles > Create role > AWS account > This account. Add
   **no** permissions, and name it `tidewater-access-test`. This matters: an administrator is let in everywhere, so
   trying as yourself proves nothing.
4. **A profile for that role.** Open the AWS settings file:

```bash
vi ~/.aws/config
```

   Add these lines. Put your account number in, and the name of the profile you sign in with:

```
[profile access-test]
role_arn = arn:aws:iam::ACCOUNT:role/tidewater-access-test
source_profile = YOUR-PROFILE
```

5. **Check that you are the test role.** The answer must hold `assumed-role/tidewater-access-test`:

```bash
aws sts get-caller-identity --profile access-test
```

6. **Name the things once** (your own values between the quotes). The first bucket:

```bash
B="FIRST-BUCKET"
```

   The bucket with its own key:

```bash
K="SECOND-BUCKET"
```

   The profile you sign in with:

```bash
ME="YOUR-PROFILE"
```

7. **Make a small file:**

```bash
echo hello > hello.txt
```

8. **Put it in the first bucket as yourself**, inside the folder `reports/`:

```bash
aws s3 cp hello.txt "s3://$B/reports/one.txt" --profile "$ME"
```

   Outside that folder:

```bash
aws s3 cp hello.txt "s3://$B/other/one.txt" --profile "$ME"
```

   In the bucket with its own key:

```bash
aws s3 cp hello.txt "s3://$K/reports/one.txt" --profile "$ME"
```


## The six tries

Steps 1 to 5 use these. **For steps 4 and 5, first run `B="$K"`**, as step 4 says.

**List inside** the folder. Works: file names are shown.

```bash
aws s3 ls "s3://$B/reports/" --profile access-test
```

**List outside** the folder. Works: file names are shown.

```bash
aws s3 ls "s3://$B/other/" --profile access-test
```

**Open** a file. Works: it prints `hello`.

```bash
aws s3 cp "s3://$B/reports/one.txt" - --profile access-test
```

**Add** a file. Works: `upload: ./hello.txt to ...`.

```bash
aws s3 cp hello.txt "s3://$B/reports/two.txt" --profile access-test
```

**Delete** a file. Works: `delete: s3://...`.

```bash
aws s3 rm "s3://$B/reports/two.txt" --profile access-test
```

**Delete a version.** First find one, as yourself:

```bash
V="$(aws s3api list-object-versions --bucket "$B" --prefix reports/one.txt --query 'Versions[0].VersionId' --output text --profile "$ME")"
```

Then try to delete it as the test role. **This must be refused at every level:**

```bash
aws s3api delete-object --bucket "$B" --key reports/one.txt --version-id "$V" --profile access-test
```

**Refused** always means the words `AccessDenied`, or `403` and `Forbidden` when opening a file. Any other error (no such
bucket, expired sign-in) is not a refusal: mend it and try again. A new grant can take a minute to work, and up to
five on the bucket with its own key, so when something that must work is refused, wait and try once more.

| Step | Level | List inside | List outside | Open | Add | Delete | Delete a version |
|---|---|---|---|---|---|---|---|
| 1 | Read, whole bucket | works | works | works | **refused** | **refused** | **refused** |
| 2 | Write, whole bucket | **refused** | **refused** | **refused** | works | works | **refused** |
| 3 | Read/write, folder `reports` | works | **refused** | works | works | works | **refused** |
| 4 | Admin, the bucket with its own key | works | works, prints nothing | works | works | works | **refused** |

## Steps 1 to 4: give each level, try, take it away

The same for each step:

1. Open the bucket's page, then **Access**, then **Add access**.
2. **Who**: pick the test role, or type its ARN. **Folder**: empty, but `reports` in step 3. **Access**: the level of the step.
3. The line under Access, and the plan after **Continue**, must say what the step says below.
4. Press **Give access**. It must end: "Done. Read back after the change: as planned."
5. The Access page must show the line named in the step (with "Grant 1 ·" before it when the name is long).
6. Run the six tries and compare them with the step's row in the table.
7. **Take the access away before the next step**: Remove on that line, then **Remove access**. It must end with the same "Done." Then
   **Open** must be refused (wait a minute first).

**Step 1. Read**

- Under Access: "Open and download files."
- The plan: "NAME can list and read objects, in the whole bucket."
- The Access page: "NAME: Read, whole bucket".

**Step 2. Write**

- Under Access: "Add, change and delete files, not open them."
- The plan: "NAME can add, replace and delete objects, not list or read them (S3 keeps the earlier versions; a version is never
  deleted), in the whole bucket."
- The Access page: "NAME: Write, whole bucket".

**Step 3. Read/write in one folder**

- Under Access: "Open, add, change and delete files."
- The plan: "NAME can list, read, add, replace and delete objects (S3 keeps the earlier versions; a version is never deleted), in
  folder reports/." and "They can see the names of the files in folder reports/ only, never outside it."
- The Access page: "NAME: Read/write, folder reports/".
- Three more tries, all of which must be **refused**. The whole bucket's list:

```bash
aws s3 ls "s3://$B/" --profile access-test
```

  A file outside the folder:

```bash
aws s3 cp "s3://$B/other/one.txt" - --profile access-test
```

  An upload outside the folder:

```bash
aws s3 cp hello.txt "s3://$B/other/two.txt" --profile access-test
```


**Step 4. Admin, on the bucket with its own key**

This is the one that used to stop with "something went wrong on its side; try again in a minute". Point the tries at the
second bucket:

```bash
B="$K"
```

- Under Access: "Read/write, plus change bucket settings."
- The plan has the step "Let them use the bucket's encryption key (KMS)", and says "Admin never covers the bucket policy, tags,
  encryption, versioning, object lock, public access block or deleting the bucket."
- The Access page: "NAME: Admin, whole bucket".
- **Before you take the access away, do step 5.**

## Step 5. What Admin may and may not change

Still as Admin on the bucket with its own key. Reading a setting **works** (it says `Enabled`):

```bash
aws s3api get-bucket-versioning --bucket "$B" --profile access-test
```

Deleting the bucket must be **refused** with `AccessDenied`. (`BucketNotEmpty` is a fail: it means the right was there. The
bucket stays either way, as it holds a file.)

```bash
aws s3api delete-bucket --bucket "$B" --profile access-test
```

Now take the access away, as in point 7 above.

## Step 6. Request numbers on and off, for one bucket

The live proof that AWS accepts the new condition on the tool's role: it may switch request numbers only on buckets of its
own account (`s3:ResourceAccount`). This costs a few cents at most: AWS charges only for hours with requests.

1. **Check that the new role is in AWS**: AWS console > IAM > Roles > the role Tidewater made > its policy. The statement
   `RequestNumbersAnyBucket` must have `s3:ResourceAccount` with your account number. If it has not, the stack still has the
   older setup file, and this step proves nothing yet.
2. Open the first bucket's page and press **Turn on request metrics**. The plan must say "About $4.80 a month, billed by AWS, until
   you turn it off."
3. Press **Turn on for $4.80 a month**. It must end: "Done. Read back after the change: as planned."
4. The bucket's page must now show **Request metrics: on**, and the button **Turn off request metrics**.
5. Press it, then **Save changes**. The same "Done." must come, and the page must show **Request metrics: off**.

**What a refusal looks like**, at point 3 or 5: "The cloud refused this change: the tool is not allowed to do it yet (a missing
permission). Nothing was changed." Under Details the step PutBucketMetricsConfiguration (or DeleteBucketMetricsConfiguration)
says AccessDenied. If point 1 was right, that means AWS does not take the condition for this call: **do not release**, and
keep the Details. If only turning off is refused, turn the numbers off by hand (AWS console > S3 > the bucket > Metrics),
or the charge goes on.

## Clean up

1. Check that both buckets' Access pages show no access for the test role, and that request metrics are off.
2. Empty both test buckets from their pages. S3 takes a few days; then delete them there.
3. Delete the role `tidewater-access-test` in IAM, and take its lines out of `~/.aws/config`.

## Result

| Step | Pass or fail | What you saw, if not as written |
|---|---|---|
| 1 Read | | |
| 2 Write | | |
| 3 Read/write, one folder | | |
| 4 Admin, own key | | |
| 5 Admin's limits | | |
| 6 Request numbers on and off | | |
