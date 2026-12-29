"""The made-up people of the sample's Access card: a large account (214 users and
roles) behind the ledgers bucket and a small one (6) in the made-up analytics account. Only serve --sample has them: any
other sample keeps the state before the permissions were given. In the shape of iam:GetAccountAuthorizationDetails, so
the sample's lists are worked out by the same code as a real account's. Nothing here is real."""

from __future__ import annotations

from typing import Any

LARGE, SMALL = 214, 6
SSO_PATH = "/aws-reserved/sso.amazonaws.com/"
READS, ADDS, DELETES = ["s3:GetObject", "s3:ListBucket"], ["s3:PutObject"], ["s3:DeleteObject", "s3:DeleteObjectVersion"]
KEY = ["kms:Decrypt", "kms:GenerateDataKey"]
LEDGERS = ["arn:aws:s3:::ledger-*", "arn:aws:s3:::ledger-*/*"]
EVERY = ["*"]
AWS_POLICIES = {"AdministratorAccess": ["*"], "ReadOnlyAccess": ["s3:Get*", "s3:List*", "kms:Decrypt", "iam:Get*", "iam:List*"]}

# name, what it may do (R read, A add, D delete), the buckets. The large account's roles, less the ones given access on a card.
ROLES = [("etl-loader", "RA", LEDGERS), ("etl-transform", "RA", LEDGERS), ("report-builder", "R", LEDGERS), ("ledger-api", "RA", LEDGERS),
         ("ledger-worker", "RAD", LEDGERS), ("billing-sync", "R", LEDGERS), ("backup-nightly", "R", EVERY), ("restore-drill", "RA", EVERY),
         ("log-collector", "R", EVERY), ("cost-reporter", "R", EVERY), ("data-quality", "R", LEDGERS), ("ml-features", "RA", LEDGERS),
         ("search-indexer", "R", LEDGERS), ("archive-mover", "RAD", EVERY), ("warehouse-loader", "RA", LEDGERS),
         ("dashboard-reader", "R", LEDGERS), ("inventory-scan", "R", EVERY), ("lambda-thumbnails", "RA", LEDGERS),
         ("glue-crawler-ledger", "R", LEDGERS), ("airflow-worker", "RAD", LEDGERS), ("support-readonly", "R", LEDGERS)]
ADMIN_ROLES = ("ci-deploy", "ops-break-glass")
GROUPS = {"administrators": ("AdministratorAccess", ("priya.nair", "lena.fischer", "sam.okafor")),
          "reviewers": ("ReadOnlyAccess", ("tom.becker", "noor.aziz", "joe.lindt", "ines.costa")),
          "platform-team": ("PlatformS3Full", ("kai.berg", "maya.lund", "omar.reyes"))}
SAME_TEAM = {"StringEquals": {"s3:ExistingObjectTag/team": "${aws:PrincipalTag/team}"}}
NOT_SURE = [("partner-reports", READS, SAME_TEAM), ("ml-training", READS + ADDS, SAME_TEAM),
            ("legacy-import", READS + ADDS, {"DateGreaterThan": {"aws:CurrentTime": "2019-01-01T00:00:00Z"}})]


def _doc(actions: list[str], buckets: list[str], condition: Any = None) -> dict[str, Any]:
    first = {"Effect": "Allow", "Action": actions, "Resource": buckets, **({"Condition": condition} if condition else {})}
    return {"Version": "2012-10-17", "Statement": [first, {"Effect": "Allow", "Action": KEY, "Resource": "*"}]}


def _may(caps: str) -> list[str]:
    return [a for cap, actions in (("R", READS), ("A", ADDS), ("D", DELETES)) if cap in caps for a in actions]


class _Account:
    def __init__(self, number: str) -> None:
        self.number = number
        self.out: dict[str, list[Any]] = {"UserDetailList": [], "GroupDetailList": [], "RoleDetailList": [], "Policies": []}

    def user(self, name: str, *inline: tuple[str, Any], attached: tuple[str, ...] = (), groups: tuple[str, ...] = ()) -> None:
        self.out["UserDetailList"].append({
            "Path": "/", "UserName": name, "UserId": f"AIDA{len(self.out['UserDetailList']):016d}",
            "Arn": f"arn:aws:iam::{self.number}:user/{name}", "GroupList": list(groups),
            "UserPolicyList": [{"PolicyName": n, "PolicyDocument": d} for n, d in inline], "AttachedManagedPolicies": self._attached(attached)})

    def role(self, name: str, *inline: tuple[str, Any], attached: tuple[str, ...] = (), path: str = "/", trust: Any = None) -> None:
        self.out["RoleDetailList"].append({
            "Path": path, "RoleName": name, "RoleId": f"AROA{len(self.out['RoleDetailList']):016d}",
            "Arn": f"arn:aws:iam::{self.number}:role{path}{name}", "AttachedManagedPolicies": self._attached(attached),
            "AssumeRolePolicyDocument": trust or {"Statement": [{"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"},
                                                                 "Action": "sts:AssumeRole"}]},
            "RolePolicyList": [{"PolicyName": n, "PolicyDocument": d} for n, d in inline]})

    def sign_in(self, name: str, *inline: tuple[str, Any], attached: tuple[str, ...] = ()) -> None:
        provider = f"arn:aws:iam::{self.number}:saml-provider/AWSSSO_0a1b2c3d4e5f6071_DO_NOT_DELETE"
        self.role(name, *inline, attached=attached, path=SSO_PATH, trust={"Statement": [
            {"Effect": "Allow", "Principal": {"Federated": provider}, "Action": "sts:AssumeRoleWithSAML"}]})

    def _attached(self, names: tuple[str, ...]) -> list[dict[str, str]]:
        return [{"PolicyName": n, "PolicyArn": self.policy_arn(n)} for n in names]

    def policy_arn(self, name: str) -> str:
        return f"arn:aws:iam::{'aws' if name in AWS_POLICIES else self.number}:policy/{name}"

    def policy(self, name: str, document: dict[str, Any]) -> None:
        self.out["Policies"].append({"PolicyName": name, "Arn": self.policy_arn(name),
                                     "PolicyVersionList": [{"VersionId": "v1", "IsDefaultVersion": True, "Document": document}]})

    def fill(self, total: int) -> None:
        """Users and roles that open nothing, up to so many: most of an account has nothing to do with one bucket."""
        kinds = ("api", "worker", "scheduler", "queue-reader", "metrics", "deploy-check", "cache", "mailer", "webhook")
        i = 0
        while len(self.out["UserDetailList"]) + len(self.out["RoleDetailList"]) < total:
            self.role(f"service-{i // len(kinds) + 1:02d}-{kinds[i % len(kinds)]}", ("logs", {"Version": "2012-10-17", "Statement": [
                {"Effect": "Allow", "Action": "logs:PutLogEvents", "Resource": "*"}]}))
            i += 1


def large(number: str) -> dict[str, list[Any]]:
    """The made-up account of many users, groups and roles, as iam:GetAccountAuthorizationDetails gives it."""
    a = _Account(number)
    for group, (policy, people) in GROUPS.items():
        a.out["GroupDetailList"].append({"Path": "/", "GroupName": group, "GroupId": f"AGPA{len(a.out['GroupDetailList']):016d}",
                                         "Arn": f"arn:aws:iam::{number}:group/{group}", "GroupPolicyList": [],
                                         "AttachedManagedPolicies": a._attached((policy,))})
        for person in people:
            a.user(person, groups=(group,))
    a.policy("PlatformS3Full", _doc(_may("RAD"), EVERY))
    a.user("luis.ortega")
    a.user("mei.tanaka", ("DataTeamBuckets", _doc(_may("RAD"), LEDGERS)))
    a.user("sam.lee", ("S3ReadEverything", _doc(_may("R"), EVERY)))
    a.user("dana.wu", ("ReadWithSecondStep", _doc(_may("R"), LEDGERS, {"Bool": {"aws:MultiFactorAuthPresent": "true"}})))
    a.user("backup-script")
    a.sign_in("AWSReservedSSO_DataEngineer_1a2b3c4d5e6f7a8b")
    a.sign_in("AWSReservedSSO_AdministratorAccess_9f8e7d6c5b4a3921", attached=("AdministratorAccess",))
    a.sign_in("AWSReservedSSO_ViewOnlyAccess_0a1b2c3d4e5f6071")
    a.role("nightly-export")
    a.role("log-shipper")
    for name, caps, buckets in ROLES:
        a.role(name, (f"{name}-s3", _doc(_may(caps), buckets)))
    for name in ADMIN_ROLES:
        a.role(name, attached=("AdministratorAccess",))
    for name, actions, condition in NOT_SURE:
        a.role(name, (f"{name}-s3", _doc(actions, LEDGERS, condition)))
    a.fill(LARGE)
    return a.out


def small(number: str) -> dict[str, list[Any]]:
    """A made-up account of a few users and roles, for the sample's other account."""
    a = _Account(number)
    a.user("alex.rivera", attached=("AdministratorAccess",))
    a.user("hana.sato")
    a.role("photo-resize")
    a.role("backup-nightly", ("BackupReadAll", _doc(_may("R"), EVERY)))
    a.fill(SMALL)
    return a.out


def page(document: dict[str, list[Any]], kinds: list[str]) -> dict[str, Any]:
    """The one page iam:GetAccountAuthorizationDetails answers with for these kinds (its Filter)."""
    if "AWSManagedPolicy" in kinds:
        return {"IsTruncated": False, "Policies": [
            {"PolicyName": n, "Arn": f"arn:aws:iam::aws:policy/{n}", "PolicyVersionList": [
                {"VersionId": "v1", "IsDefaultVersion": True, "Document": {"Version": "2012-10-17", "Statement": [
                    {"Effect": "Allow", "Action": actions, "Resource": "*"}]}}]} for n, actions in AWS_POLICIES.items()]}
    return {"IsTruncated": False, **document}


def added(number: str, group_role: str, group_id: str) -> list[tuple[str, str, str, str]]:
    """What was added on the card in the large account: (the bucket's key in the seed, who, level, folder)."""
    iam = f"arn:aws:iam::{number}"
    return [("finance-ledgers", f"{iam}:role/nightly-export", "write", "monthly"),
            ("finance-ledgers", f"group:{number}:{group_id}:role:{group_role}", "read", ""),
            ("finance-ledgers", f"person:{number}:hana.sato", "read-write", "year-end"),
            # Two more by name, so End user services shows somebody without a role three buckets, one of them not sure (the ledgers).
            ("web-assets", f"person:{number}:hana.sato", "read", ""),
            ("marketing-campaigns", f"person:{number}:hana.sato", "read-write", ""),
            ("finance-ledgers", f"{iam}:user/luis.ortega", "read", ""),
            ("finance-ledgers", f"{iam}:user/mei.tanaka", "read", ""),
            ("finance-ledgers", f"{iam}:role/log-shipper", "write", "")]


def added_small(number: str) -> list[tuple[str, str, str, str]]:
    """The same for the small account."""
    iam = f"arn:aws:iam::{number}"
    return [("analytics-unload", f"{iam}:role/photo-resize", "read-write", "daily"), ("analytics-unload", f"{iam}:user/hana.sato", "read", "")]
