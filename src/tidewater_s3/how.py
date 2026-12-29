"""How it works: the nightly check in six short steps and a short never list, for the console's agent page.

The console draws them on the agent's page under "How it works" (its docs/console-plugins.md, "Home and agent pages":
`how: {steps: [{title, line?}], never?: [text]}` on the agent's own summary page): each step's title is its first
sentence and its line the one or two after it; the never list is read after the console's heading "What it never does".

Every sentence is held to the code by tests/test_how_it_works.py. Where each comes from:
1. settings.check_time (Settings > Nightly check > Runs at); nightly.Nightly.due makes up a night the computer was off.
   A source install has a timer instead (tw-s3 schedule), and the sample runs no check.
2. check.check lists every bucket and checks those whose tag says this tool made or adopted them; the rest are skipped.
3. check.py only reads settings. Two kinds of files that AWS itself writes are read as well: the access logs
   (forgotten.LogReader, after the check, when access_log_reads is on) and the manifest of an inventory report
   (inventory_health.InventoryReader: never the lists of file names).
4. check._one builds what the bucket should be from its tags and today's settings; outside.refresh reads CloudTrail.
5. state.State.save_check keeps it in the state folder; web._check_page lists the latest checks as runs (Activity tab).
6. web.BucketsTool.needs asks the person; nothing here or there applies a plan.
"""

from __future__ import annotations

from typing import Any

# The first words of every AWS call the check may make: each one only reads (the test runs a whole check and looks).
READ_CALLS = ("get_", "list_", "head_", "describe_", "lookup_")

NEVER_CHANGES = "Change or delete a bucket, or any setting in AWS."
NEVER_FILES = "Open your own files. It reads only the access logs and report summaries that AWS writes."
NEVER_FILES_NO_LOGS = "Open your own files. It reads only the report summaries that AWS writes."
NEVER_TURNS_ON = "Turn on anything that costs money."

FINDS = ("It finds your buckets.", "It checks only the buckets you made or adopted with Tidewater. It skips all others.")
READS = "It reads each bucket's settings."
READS_LOGS = ("It never opens your own files. It does read the access logs that AWS writes, to count reads and writes, "
              "and it checks that AWS's file-list reports arrive.")
READS_NO_LOGS = "It never opens your own files. It does check that AWS's file-list reports arrive."
COMPARES = ("It looks for differences.",
            "It compares each setting with what you chose for the bucket and with your Settings today. It also reads "
            "AWS's record of changes (CloudTrail) to find changes made outside Tidewater.")
SAVES = ("It saves the results on the computer that runs Tidewater.",
         "Nothing is written to AWS. You can see the latest checks under Activity.")
TELLS = ("It tells you when a bucket no longer matches your rules.",
         "You see the fix first. Nothing is fixed until you say yes.")


def when_step(check_time: str, service: bool, sample: bool = False) -> tuple[str, str]:
    """When the check runs: the packaged service runs it itself (nightly.Nightly); another install has a timer
    (tw-s3 schedule) or a person's own tw-s3 check --save; sample mode has no AWS to check."""
    if sample:
        return ("On a real install, it runs every night.", "This is example data, so no check runs here.")
    if service:
        return (f"It runs every night at {check_time}.",
                "You can change the time in Settings. If the computer is off at that time, the check runs when it is "
                "back on.")
    return (f"It runs every night at {check_time}, once its timer is installed.",
            "The command tw-s3 schedule writes the timer. You can also run a check yourself with tw-s3 check --save.")


def never(access_logs: bool = True) -> list[str]:
    """The list of what the check never does. access_logs: whether it reads the access logs, which the line about files then names."""
    return [NEVER_CHANGES, NEVER_FILES if access_logs else NEVER_FILES_NO_LOGS, NEVER_TURNS_ON]


def check_how(check_time: str, service: bool, sample: bool = False, access_logs: bool = True) -> dict[str, Any]:
    """The nightly check in six steps, and what it never does."""
    steps = [when_step(check_time, service, sample), FINDS, (READS, READS_LOGS if access_logs else READS_NO_LOGS),
             COMPARES, SAVES, TELLS]
    return {"steps": [{"title": title, "line": line} for title, line in steps], "never": never(access_logs)}
