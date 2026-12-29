"""The examples at the end of each command's --help.

Every one runs as written: tests/test_help_text.py finds them in the printed help and runs them in sample mode
(made-up buckets, no AWS), so a name or flag that stops working fails there. The names are the sample's own.
"" is tw-s3 --help itself.
"""

from __future__ import annotations

import argparse
import shlex

HEADING = "examples:"
WIDTH = 80

# command -> (what to type after tw-s3, what it does)
EXAMPLES: dict[str, tuple[tuple[str, str], ...]] = {
    "": (
        ("doctor",
         "see what is missing before you start"),
        ("new --help",
         "one command's options and examples"),
        ("serve --sample",
         "try the pages with made-up data, no AWS"),
        ("check",
         "see which buckets differ from what they should be"),
    ),
    "new": (
        ("new --owner sales --project crm --environment dev --sensitivity internal --retention standard",
         "preview a project's bucket, kept for the standard time"),
        ("new --owner sales --project crm --environment dev --sensitivity internal --retention standard "
         "--folder landing=30 --apply",
         "make it, with a folder whose files go after 30 days"),
        ("new --owner ana-ruiz --personal --environment dev --sensitivity internal --retention 90 "
         "--plan-file plan.json",
         "preview a personal bucket and save the plan"),
    ),
    "apply": (
        ("apply plan.json",
         "make what plan.json says, then read it back to prove it"),
        ("apply plan.json --resume",
         "finish it after an apply that was cut short"),
    ),
    "undo": (
        ("undo 20261218T093000000Z-crm-prod-use1-k3x9-limit-1a2b3c4d5e6f.json",
         "preview the way back from that apply"),
        ("undo 20261218T093000000Z-crm-prod-use1-k3x9-limit-1a2b3c4d5e6f.json --apply",
         "go back"),
    ),
    "notify": (
        ("notify crm-prod-use1-k3x9 created arn:aws:sqs:us-east-1:111122223333:incoming",
         "preview a message to a queue for each new file"),
        ("notify crm-prod-use1-k3x9 created arn:aws:sqs:us-east-1:111122223333:incoming --folder landing "
         "--apply --confirm crm-prod-use1-k3x9",
         "turn it on for one folder"),
    ),
    "cors": (
        ("cors crm-prod-use1-k3x9",
         "show the bucket's CORS rules"),
        ("cors crm-prod-use1-k3x9 read https://app.example.com",
         "preview letting one website read"),
        ("cors crm-prod-use1-k3x9 read-upload https://app.example.com --apply",
         "let it read and upload"),
        ("cors crm-prod-use1-k3x9 off --apply",
         "stop all websites"),
    ),
    "scan": (
        ("scan crm-prod-use1-k3x9 on --folder incoming",
         "preview scanning one folder's new uploads"),
        ("scan crm-prod-use1-k3x9 on --apply --confirm crm-prod-use1-k3x9",
         "scan every new upload"),
        ("scan crm-prod-use1-k3x9 off --apply --confirm crm-prod-use1-k3x9",
         "stop scanning"),
    ),
    "tables": (
        ("tables list",
         "list the table buckets"),
        ("tables new sales-lake --owner sales --environment prod --sensitivity internal --apply",
         "make one"),
        ("tables namespace sales-lake add orders --apply",
         "add a namespace (a group of tables)"),
        ("tables delete sales-lake --apply --confirm sales-lake",
         "delete it"),
    ),
    "replicate": (
        ("replicate crm-prod-use1-k3x9 ledger-prod-euw1-r6d3",
         "preview copying new files to another bucket"),
        ("replicate crm-prod-use1-k3x9 ledger-prod-euw1-r6d3 --folder raw --existing",
         "one folder, with the files already there"),
        ("replicate crm-prod-use1-k3x9 off",
         "preview stopping the copies"),
    ),
    "storage": (
        ("storage crm-prod-use1-k3x9",
         "show what moves where, and when"),
        ("storage crm-prod-use1-k3x9 smart",
         "preview letting S3 pick the cheapest storage"),
        ("storage crm-prod-use1-k3x9 STANDARD_IA:30 --count-files",
         "count what would move or expire in 30 days"),
        ("storage crm-prod-use1-k3x9 --old-version-days 30 --apply",
         "keep earlier versions for 30 days"),
    ),
    "tiering": (
        ("tiering crm-prod-use1-k3x9 on --archive 90 --deep 180",
         "preview archiving files unread for 90 and 180 days"),
        ("tiering crm-prod-use1-k3x9 off",
         "preview stopping it"),
    ),
    "inventory": (
        ("inventory crm-prod-use1-k3x9 weekly",
         "preview a weekly list of files"),
        ("inventory crm-prod-use1-k3x9 daily --versions all --apply",
         "a daily list, with earlier versions"),
    ),
    "empty": (
        ("empty campaigns-qa-use1-m4q1",
         "preview what would be deleted"),
        ("empty campaigns-qa-use1-m4q1 --apply --confirm campaigns-qa-use1-m4q1",
         "start deleting everything in it"),
        ("empty campaigns-qa-use1-m4q1 --stop --apply",
         "stop; what is already gone stays gone"),
    ),
    "lock": (
        ("lock crm-prod-use1-k3x9 --lock-days 30",
         "preview locking each new version for 30 days"),
        ("lock crm-prod-use1-k3x9 --lock-days 30 --apply --confirm crm-prod-use1-k3x9",
         "turn it on (it can never be turned off)"),
    ),
    "limit": (
        ("limit crm-prod-use1-k3x9 500 --apply",
         "alert when it grows past 500 GB"),
        ("limit crm-prod-use1-k3x9 off --apply",
         "remove its own limit"),
    ),
    "backup": (
        ("backup crm-prod-use1-k3x9 daily",
         "preview daily backups, with their cost"),
        ("backup crm-prod-use1-k3x9 weekly --days 90 --apply",
         "weekly backups, each kept 90 days"),
        ("backup crm-prod-use1-k3x9 off --apply --confirm crm-prod-use1-k3x9",
         "stop (backups already made stay)"),
    ),
    "grant": (
        ("grant crm-prod-use1-k3x9 arn:aws:iam::111122223333:role/reports read",
         "preview letting a role read the bucket"),
        ("grant crm-prod-use1-k3x9 arn:aws:iam::111122223333:role/reports read-write --folder landing "
         "--apply",
         "let it read and write one folder"),
    ),
    "revoke": (
        ("revoke crm-prod-use1-k3x9 arn:aws:iam::111122223333:role/reports read",
         "preview taking the access back"),
        ("revoke crm-prod-use1-k3x9 arn:aws:iam::111122223333:role/reports read --apply",
         "take it back"),
    ),
    "access-point": (
        ("access-point crm-prod-use1-k3x9 list",
         "list the bucket's access points"),
        ("access-point crm-prod-use1-k3x9 add analysts --folder reports/",
         "preview one that only reads reports/"),
    ),
    "network": (
        ("network crm-prod-use1-k3x9",
         "show the rule, if it has one"),
        ("network crm-prod-use1-k3x9 only --vpce vpce-0a1b2c3d4e5f60718",
         "preview allowing one network only"),
        ("network crm-prod-use1-k3x9 any",
         "preview allowing any network again"),
    ),
    "change": (
        ("change crm-prod-use1-k3x9 --retention 90 --tag team=blue",
         "preview a shorter keep time and a tag"),
        ("change crm-prod-use1-k3x9 --add-folder exports=7 --apply --confirm crm-prod-use1-k3x9",
         "add a folder whose files go after 7 days"),
    ),
    "adopt": (
        ("adopt old-website-backup-2019 --owner sales --project web --environment prod --sensitivity "
         "internal --retention standard",
         "preview what would change on it"),
    ),
    "stop-managing": (
        ("stop-managing campaigns-qa-use1-m4q1",
         "preview which tags go and what goes on in AWS"),
        ("stop-managing campaigns-qa-use1-m4q1 --apply",
         "stop managing it; the bucket and its files stay"),
    ),
    "delete": (
        ("delete crm-dev-use1-a7f3",
         "show the plan, then ask for the name before deleting"),
        ("delete crm-dev-use1-a7f3 --confirm crm-dev-use1-a7f3",
         "delete without asking (for scripts)"),
    ),
    "regions": (
        ("regions",
         "show every region in service"),
        ("regions --json",
         "the same for a script"),
    ),
    "export": (
        ("export crm-prod-use1-k3x9 --out main.tf.json",
         "write one bucket as OpenTofu code"),
        ("export --all --format terraform --out modules",
         "write every managed bucket, one module each"),
    ),
    "check": (
        ("check",
         "check every managed bucket"),
        ("check --region us-east-1 --fix-plan --plan-dir repairs",
         "save a repair plan for each one that differs"),
    ),
    "serve": (
        ("serve --sample",
         "made-up data, to look around with no AWS"),
        ("serve",
         "your own account, for the console"),
    ),
    "schedule": (
        ("schedule",
         "print the systemd timer files"),
        ("schedule --kind cron --dir units",
         "write a cron file into the folder units"),
    ),
    "openapi": (
        ("openapi",
         "print it"),
    ),
    "setup": (
        ("setup --offline",
         "preview the role without reaching AWS"),
        ("setup --kms --log-buckets --offline",
         "also keys and log buckets; with --apply in place of --offline, make them"),
    ),
    "doctor": (
        ("doctor",
         "look at everything, the AWS sign-in too"),
        ("doctor --profile home --settings home.toml",
         "with the profile and settings file you mean to use"),
    ),
    "uninstall": (
        ("uninstall",
         "list everything and how to remove it"),
        ("uninstall --account-id 111122223333",
         "name that account in the commands"),
        ("uninstall --stays-in-aws",
         "only what stays once the tool is gone from this machine"),
    ),
    "install": (
        ("install",
         "preview plugging in"),
        ("install --apply --dir units",
         "plug in, and write the service's files into units"),
    ),
    "copy-jobs": (
        ("copy-jobs --json crm-prod-use1-k3x9",
         "see as JSON whether its one-time copy runs, stopped or waits for a yes"),
    ),
    "who": (
        ("who crm-prod-use1-k3x9",
         "list every person, role and account that can reach it"),
    ),
    "access": (
        ("access crm-prod-use1-k3x9",
         "print its link, addresses and ready commands"),
    ),
    "tips": (
        ("tips",
         "list them"),
    ),
    "sizes": (
        ("sizes",
         "list every bucket"),
    ),
    "reads": (
        ("reads",
         "list every bucket"),
    ),
    "exposure": (
        ("exposure",
         "show the score and what lowers it"),
    ),
    "accounts": (
        ("accounts",
         "list them"),
        ("accounts --refresh",
         "read AWS Organizations again first"),
    ),
    "history": (
        ("history",
         "data stored, for the last 12 months"),
        ("history --metric cost --range 90d",
         "cost, for the last 3 months"),
    ),
    "owners": (
        ("owners",
         "list the owners known here"),
        ("owners --refresh",
         "read the Identity Center list again first"),
    ),
    "settings": (
        ("settings",
         "show them all"),
        ("settings --settings home.toml",
         "show them with another settings file"),
        ("settings --upgrade --settings home.toml",
         "after an upgrade: show the lines of the file that are no longer used"),
    ),
    "files": (
        ("files crm-prod-use1-k3x9 reports/ --sample",
         "try it with made-up files"),
        ("files crm-prod-use1-k3x9 reports/ --profile me",
         "your own bucket, on your own sign-in"),
        ("files crm-prod-use1-k3x9 reports/ --encryption --sample",
         "also how each file is encrypted"),
        ("files crm-prod-use1-k3x9 reports/ --metadata --sample",
         "also content type and user metadata"),
        ("files crm-prod-use1-k3x9 reports/ --checksums --sample",
         "also the checksum S3 keeps for each file"),
        ("files crm-prod-use1-k3x9 reports/ --tag project=crm --sample",
         "only the files with this tag"),
    ),
    "get": (
        ("get crm-prod-use1-k3x9 README.txt --sample",
         "try it with a made-up file"),
        ("get crm-prod-use1-k3x9 README.txt copy.txt --profile me",
         "download it as copy.txt"),
    ),
    "put": (
        ("put crm-prod-use1-k3x9 july.csv reports/ --sample",
         "try it; nothing is sent"),
        ("put crm-prod-use1-k3x9 july.csv reports/ --profile me",
         "upload july.csv into reports/"),
        ("put crm-prod-use1-k3x9 july.csv reports/ --resume --profile me",
         "carry on after a cut"),
    ),
    "uploads": (
        ("uploads crm-prod-use1-k3x9 --sample",
         "try it with a made-up upload"),
        ("uploads crm-prod-use1-k3x9 reports/ --profile me",
         "one folder of your own bucket"),
    ),
    "versions": (
        ("versions crm-prod-use1-k3x9 notes/plan.md --sample",
         "try it with a made-up file"),
        ("versions crm-prod-use1-k3x9 notes/plan.md --at 2026-12-01 --profile me",
         "the version that was the file on that day"),
    ),
    "old-versions": (
        ("old-versions crm-prod-use1-k3x9 --sample",
         "try it with made-up files"),
        ("old-versions crm-prod-use1-k3x9 --days 3 --sample",
         "what a rule of 3 days would remove; nothing is saved"),
        ("old-versions crm-prod-use1-k3x9 --file notes/plan.md --sample",
         "the earlier versions of one file"),
        ("old-versions crm-prod-use1-k3x9 reports/ --profile me",
         "one folder of your own bucket"),
    ),
    "link": (
        ("link crm-prod-use1-k3x9 README.txt --sample",
         "try it with a made-up file"),
        ("link crm-prod-use1-k3x9 README.txt --hours 24 --profile me",
         "a link that works for 24 hours"),
    ),
    "rm": (
        ("rm crm-prod-use1-k3x9 README.txt --sample",
         "try it with a made-up file"),
        ("rm crm-prod-use1-k3x9 README.txt --confirm README.txt --profile me",
         "delete it without asking (for scripts)"),
        ("rm crm-prod-use1-k3x9 reports/ --folder --confirm reports/ --sample",
         "delete everything in a folder"),
    ),
    "restore": (
        ("files crm-prod-use1-k3x9 notes/ --versions --sample",
         "find the version's ID"),
        ("restore crm-prod-use1-k3x9 notes/plan.md v5a --sample",
         "bring that version back"),
    ),
    "class": (
        ("class crm-prod-use1-k3x9 reports/2026-11.csv GLACIER_IR --sample",
         "see the minimum days, fees and way back"),
        ("class crm-prod-use1-k3x9 reports/2026-11.csv GLACIER_IR --profile me --apply",
         "move it"),
    ),
}


def lines(command: str) -> list[str]:
    """The command as typed, in lines of at most WIDTH columns, joined with the shell's backslash."""
    parts: list[str] = []
    for word in shlex.split(command):
        word = shlex.quote(word)
        if parts and parts[-1].startswith("--") and " " not in parts[-1] and not word.startswith("--"):
            parts[-1] += " " + word   # a flag stays on one line with its value
        else:
            parts.append(word)
    out, line = [], "  tw-s3"
    for word in parts:
        if len(line) + len(word) + 3 > WIDTH and line.strip():   # a space, and " \\" if another line follows
            out.append(line + " \\")
            line = "       "
        line += " " + word
    return [*out, line]


def epilog(name: str) -> str:
    """The examples part of a command's help; a command with none fails here, so it is never forgotten."""
    out = [HEADING]
    for command, words in EXAMPLES[name]:
        out += [*lines(command), f"      {words}"]
    return "\n".join(out)


class HelpWithExamples(argparse.HelpFormatter):
    """argparse's own layout, but the examples keep their lines."""

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        if text.startswith(HEADING):
            return text
        return super()._fill_text(text, width, indent)
